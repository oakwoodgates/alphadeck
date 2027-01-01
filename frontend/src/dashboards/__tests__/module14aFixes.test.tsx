import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { lazy } from "react";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { PlaybookListItemOut } from "../../api/buildHooks";
import { DashboardShell } from "../DashboardShell";
import { DASHBOARD_GROUPS, groupDashboards } from "../groups";
import { DASHBOARDS, type DashboardEntry } from "../registry";
import type { PlaybookFilterState } from "../PlaybookFilter";
import { playbooksByThesis } from "../playbookUtils";

import ChainMap from "../chain-map/ChainMap";
import ChainWave from "../chain-wave/ChainWave";
import CockpitDashboard from "../cockpit/CockpitDashboard";
import Etfs from "../etfs/Etfs";
import FilingStream from "../filing-stream/FilingStream";
import FundamentalsMultiples from "../fundamentals-multiples/FundamentalsMultiples";
import { sortRows as sortHotRows } from "../hot-board/hotView";
import { row as hotRow } from "../hot-board/__tests__/fixtures";
import { dailyStateCounts, viewFor } from "../idea-timeline/timeline";
import type { IdeaTimelineRowOut } from "../idea-timeline/useIdeaTimeline";
import Landing from "../landing/Landing";
import { buildTree, DEFAULT_OPTS } from "../market-map/mapView";
import { twoCards as marketTwoCards } from "../market-map/__tests__/fixture";
import NarrativeIndex from "../narrative-index/NarrativeIndex";
import OverlapMap from "../overlap-map/OverlapMap";
import { moveFocus, scopeOverlapData } from "../overlap-map/mapView";
import { overlapFixture } from "../overlap-map/__tests__/fixture";
import { buildAxis, dayNum, geometry } from "../record-timeline/timeline";
import type { TimelineEpisode } from "../record-timeline/useRecordTimeline";
import RecordWeek from "../record-week/RecordWeek";
import { ep as rwEp, payload as rwPayload, thesis as rwThesis } from "../record-week/__tests__/fixtures";
import ResultsWall from "../results-wall/ResultsWall";
import { ep as wallEp, thesis as wallThesis } from "../results-wall/__tests__/fixtures";
import SharedNames from "../shared-names/SharedNames";
import TickerLookup from "../ticker-lookup/TickerLookup";
import { payload as tlPayload, SID as TL_SID } from "../ticker-lookup/__tests__/fixtures";
import { catalog as tlCatalog, indicatorRead as tlIndicatorRead } from "../ticker-lookup/__tests__/indicatorFixtures";
import TriggerLog from "../trigger-log/TriggerLog";
import { page as tlogPage, row as tlogRow } from "../trigger-log/__tests__/fixtures";
import WhatChanged from "../what-changed/WhatChanged";
import YourCalls from "../your-calls/YourCalls";
import { ep as ycEp, response as ycResponse, thesis as ycThesis } from "../your-calls/__tests__/fixtures";
import { CARDS as FM_CARDS, payload as fmPayload } from "../fundamentals-multiples/__tests__/fixtures";
import type { ChainWaveCellOut, ChainWaveOut, ChainWaveWeekOut } from "../chain-wave/useChainWave";
import type { EtfsOut } from "../etfs/useEtfs";
import type { FilingStreamOut } from "../filing-stream/useFilingStream";
import type { LandingOut } from "../landing/useLanding";
import type { NarrativeIndexOut } from "../narrative-index/useNarrativeIndex";
import type { SharedNamesOut } from "../shared-names/useSharedNames";
import type { WhatChangedOut } from "../what-changed/useWhatChanged";

const h = vi.hoisted(() => ({
  theses: { isLoading: false, isError: false, error: null as unknown, data: undefined as unknown },
  useRecordWeek: vi.fn(),
  useYourCalls: vi.fn(),
  useResultsWall: vi.fn(),
  useChainWave: vi.fn(),
  useChainWaveCards: vi.fn(),
  useChainWavePlaybooks: vi.fn(),
  useChainWavePlaybook: vi.fn(),
  useChainMap: vi.fn(),
  useChainMapCards: vi.fn(),
  useOverlapMap: vi.fn(),
  useEtfs: vi.fn(),
  useNarrativeIndex: vi.fn(),
  useNarrativeCard: vi.fn(),
  useTriggerLog: vi.fn(),
  useSharedNames: vi.fn(),
  useWhatChanged: vi.fn(),
  useFilingStream: vi.fn(),
  useFilingStreamCards: vi.fn(),
  useLanding: vi.fn(),
  useFundamentalsMultiples: vi.fn(),
  useMultiplesCards: vi.fn(),
  useResolveTicker: vi.fn(),
  useTickerLookup: vi.fn(),
  useTickerLookupPriceWindow: vi.fn(),
  useIndicatorCatalog: vi.fn(),
  useTickerLookupIndicators: vi.fn(),
  fetchResolve: vi.fn(),
  useResolveSecurities: vi.fn(),
  playbookFilter: {
    playbooks: [] as PlaybookListItemOut[],
    selectedId: null as string | null,
    setSelectedId: vi.fn(),
    activePlaybook: null as PlaybookListItemOut | null,
    cardIds: null as ReadonlySet<string> | null,
    byThesis: new Map<string, PlaybookListItemOut[]>(),
  } satisfies PlaybookFilterState,
}));

vi.mock("lightweight-charts", () => {
  const series = { setData: vi.fn(), setMarkers: vi.fn(), createPriceLine: vi.fn() };
  const timeScale = { fitContent: vi.fn() };
  const chart = {
    addLineSeries: vi.fn(() => series),
    addHistogramSeries: vi.fn(() => series),
    priceScale: vi.fn(() => ({ applyOptions: vi.fn() })),
    timeScale: vi.fn(() => timeScale),
    subscribeCrosshairMove: vi.fn(),
    unsubscribeCrosshairMove: vi.fn(),
    applyOptions: vi.fn(),
    remove: vi.fn(),
  };
  return {
    createChart: vi.fn(() => chart),
    ColorType: { Solid: "solid" },
    LineStyle: { Solid: 0, Dotted: 1, Dashed: 2 },
  };
});

vi.mock("../../api/hooks", async (orig) => {
  const actual = await orig<typeof import("../../api/hooks")>();
  return {
    ...actual,
    useTheses: () => h.theses,
    useRecordStart: () => ({ data: undefined }),
    useResolveSecurities: h.useResolveSecurities,
    useLogout: () => ({ isPending: false, mutate: vi.fn() }),
  };
});

vi.mock("../../api/buildHooks", async (orig) => {
  const actual = await orig<typeof import("../../api/buildHooks")>();
  return {
    ...actual,
    usePlaybooks: () => ({ data: h.playbookFilter.playbooks, isLoading: false, error: null }),
  };
});

vi.mock("../PlaybookFilter", () => ({
  usePlaybookFilter: () => h.playbookFilter,
  PlaybookFilter: () => null,
}));

vi.mock("../../build/BlueprintWizard", () => ({
  BlueprintWizard: () => <div data-testid="blueprint-wizard">wizard</div>,
}));

vi.mock("../../cockpit/Cockpit", () => ({
  Cockpit: ({ thesisId }: { thesisId: string }) => <div data-testid="cockpit-body">{thesisId}</div>,
}));

vi.mock("../../scoreboard/EpisodeScorecard", () => ({
  EpisodeScorecard: ({ ep, asof }: { ep: { ticker?: string | null }; asof: string }) => (
    <div data-testid="mock-scorecard">
      {ep.ticker}@{asof}
    </div>
  ),
}));

vi.mock("../../scoreboard/PriceSparkline", () => ({
  PriceSparkline: () => <div data-testid="mock-sparkline" />,
}));

vi.mock("../CompanyDrawer", () => ({
  CompanyDrawer: ({ selection }: { selection: { thesisId: string; nameKey: string } }) => (
    <div data-testid="mock-company-drawer">
      {selection.thesisId}:{selection.nameKey}
    </div>
  ),
}));

vi.mock("../record-week/useRecordWeek", () => ({ useRecordWeek: h.useRecordWeek }));
vi.mock("../your-calls/useYourCalls", () => ({ useYourCalls: h.useYourCalls }));
vi.mock("../results-wall/useResultsWall", () => ({ useResultsWall: h.useResultsWall }));
vi.mock("../chain-wave/useChainWave", () => ({
  useChainWave: h.useChainWave,
  useChainWaveCards: h.useChainWaveCards,
  useChainWavePlaybooks: h.useChainWavePlaybooks,
  useChainWavePlaybook: h.useChainWavePlaybook,
}));
vi.mock("../chain-map/useChainMap", () => ({
  useChainMap: h.useChainMap,
  useChainMapCards: h.useChainMapCards,
}));
vi.mock("../overlap-map/useOverlapMap", () => ({ useOverlapMap: h.useOverlapMap }));
vi.mock("../etfs/useEtfs", () => ({ useEtfs: h.useEtfs }));
vi.mock("../narrative-index/useNarrativeIndex", () => ({
  useNarrativeIndex: h.useNarrativeIndex,
  useNarrativeCard: h.useNarrativeCard,
}));
vi.mock("../trigger-log/useTriggerLog", () => ({ useTriggerLog: h.useTriggerLog }));
vi.mock("../shared-names/useSharedNames", () => ({ useSharedNames: h.useSharedNames }));
vi.mock("../what-changed/useWhatChanged", () => ({ useWhatChanged: h.useWhatChanged }));
vi.mock("../filing-stream/useFilingStream", () => ({
  useFilingStream: h.useFilingStream,
  useFilingStreamCards: h.useFilingStreamCards,
}));
vi.mock("../landing/useLanding", () => ({ useLanding: h.useLanding }));
vi.mock("../fundamentals-multiples/useFundamentalsMultiples", () => ({
  useFundamentalsMultiples: h.useFundamentalsMultiples,
  useMultiplesCards: h.useMultiplesCards,
}));
vi.mock("../ticker-lookup/useTickerLookup", () => ({
  useResolveTicker: h.useResolveTicker,
  useTickerLookup: h.useTickerLookup,
  useTickerLookupPriceWindow: h.useTickerLookupPriceWindow,
  useIndicatorCatalog: h.useIndicatorCatalog,
  useTickerLookupIndicators: h.useTickerLookupIndicators,
  fetchResolve: h.fetchResolve,
}));

const makePlaybook = (id: string, name: string, thesisIds: string[]): PlaybookListItemOut => ({
  id,
  name,
  narrative: "",
  archived: false,
  created_at: "2026-06-01T00:00:00Z",
  updated_at: "2026-06-01T00:00:00Z",
  total_inbox_count: 0,
  total_unseen_inbox: 0,
  cards: thesisIds.map((thesis_id, position) => ({
    thesis_id,
    name: `Card ${thesis_id}`,
    state: "incubating",
    verdict: "not_yet",
    grade: null,
    position,
    role_note: null,
    voting_count: 2,
    silent_count: 0,
    etf_count: 0,
    unmatched_count: 0,
    inbox_count: 0,
    inbox_unseen_count: 0,
    return_1w: null,
    return_1m: null,
    unpriced_1w_count: 0,
    unpriced_1m_count: 0,
    armed_count: 0,
    archived: false,
  })),
});

function setPlaybookState(playbooks: PlaybookListItemOut[], selectedId: string | null) {
  const active = selectedId ? (playbooks.find((p) => p.id === selectedId) ?? null) : null;
  h.playbookFilter = {
    playbooks,
    selectedId: active?.id ?? null,
    setSelectedId: vi.fn(),
    activePlaybook: active,
    cardIds: active ? new Set((active.cards ?? []).map((c) => c.thesis_id)) : null,
    byThesis: playbooksByThesis(playbooks),
  };
}

beforeEach(() => {
  vi.clearAllMocks();
  h.theses = { isLoading: false, isError: false, error: null, data: undefined };
  setPlaybookState([], null);
  h.useResolveSecurities.mockReturnValue({ data: [], isLoading: false, error: null });
});

describe("1. Scoreboard Labs tagging & openCompanyInCockpit", () => {
  const LAB_SLUGS = ["record-lanes", "record-timeline", "your-calls", "results-wall", "record-week"];

  it("places the 5 Scoreboard Labs dashboards in the scoreboard group with status scoreboard-lab and openCompanyInCockpit", () => {
    const filingsIdx = DASHBOARD_GROUPS.findIndex((g) => g.key === "filings");
    expect(DASHBOARD_GROUPS[filingsIdx + 1]).toEqual({ key: "scoreboard", label: "Scoreboard Labs" });

    for (const slug of LAB_SLUGS) {
      const entry = DASHBOARDS.find((d) => d.slug === slug);
      expect(entry, slug).toMatchObject({
        group: "scoreboard",
        status: "scoreboard-lab",
        openCompanyInCockpit: true,
      });
    }

    const grouped = groupDashboards(DASHBOARDS);
    const sbGroup = grouped.find((g) => g.key === "scoreboard");
    expect(sbGroup?.label).toBe("Scoreboard Labs");
    expect(sbGroup?.items.map((d) => d.slug)).toEqual(LAB_SLUGS);
  });

  it("DashboardShell routes company clicks straight to Cockpit when openCompanyInCockpit is true", async () => {
    const onSelectThesis = vi.fn();
    const labEntry: DashboardEntry = {
      slug: "syn-lab",
      order: 999,
      label: "Synthetic Lab",
      description: "Synthetic scoreboard lab entry.",
      group: "scoreboard",
      status: "scoreboard-lab",
      asofAware: true,
      openCompanyInCockpit: true,
      component: lazy(() =>
        Promise.resolve({
          default: ({ onSelectThesis: open }: { onSelectThesis: (id: string, nameKey?: string | null) => void }) => (
            <button type="button" onClick={() => open("t-syn", "TST1")}>
              Open in Cockpit
            </button>
          ),
        }),
      ),
    };

    render(
      <MemoryRouter>
        <DashboardShell
          entry={labEntry}
          asof="2026-10-28"
          onAsofChange={() => {}}
          onSelectThesis={onSelectThesis}
        />
      </MemoryRouter>,
    );

    await userEvent.click(await screen.findByRole("button", { name: "Open in Cockpit" }));
    expect(onSelectThesis).toHaveBeenCalledWith("t-syn", "TST1");
    expect(screen.queryByTestId("mock-company-drawer")).toBeNull();
    expect(screen.getByText("scoreboard-lab")).toHaveClass("dash-status");
  });
});

describe("2. Unbounded focus/hover index guards in chain-wave and overlap-map", () => {
  const makeWeeks = (n: number): ChainWaveWeekOut[] =>
    Array.from({ length: n }, (_, i) => ({
      monday: `2026-09-${String(i + 1).padStart(2, "0")}`,
      first_session: `2026-09-${String(i + 1).padStart(2, "0")}`,
      close: `2026-09-${String(i + 1).padStart(2, "0")}`,
      sessions: 5,
      to_date: i === n - 1,
    }));

  const makeCell = (diff: number): ChainWaveCellOut => ({
    diff,
    ret: diff + 1,
    spy: 1,
    names: 2,
    gap: null,
  });

  const makeWave = (nWeeks: number): ChainWaveOut => ({
    asof: "2026-10-28",
    thesis_id: "t-syn",
    thesis_name: "Alpha Card",
    weeks: nWeeks as 13 | 26 | 52,
    include_silent: false,
    thin_below: 3,
    links_today: 1,
    basket_rows: 2,
    silent_rows: 0,
    unresolved_rows: 0,
    roles_set: 0,
    roster_fallback: false,
    spy_available: true,
    session_source: "benchmarks",
    sessions: nWeeks * 5,
    first_session: "2026-09-01",
    last_session: "2026-10-28",
    windows: [13, 26, 52],
    readout_weeks: 4,
    week_columns: makeWeeks(nWeeks),
    spy: Array.from({ length: nWeeks }, () => makeCell(0)),
    rows: [
      {
        key: "link:Core",
        kind: "link",
        label: "Core",
        role: null,
        names: 2,
        priced: 2,
        thin: false,
        cells: Array.from({ length: nWeeks }, () => makeCell(1.5)),
        members: [],
      },
    ],
    readout: null,
    flagged: [],
    cache: "hit",
    compute_ms: 5,
  });

  it("ChainWave survives shrinking week columns after keyboard focus and clears hover on blur", () => {
    h.useChainWaveCards.mockReturnValue({
      data: { cards: [{ thesis_id: "t-syn", name: "Alpha Card", links: 1 }] },
      isLoading: false,
      error: null,
    });
    h.useChainWavePlaybooks.mockReturnValue({ data: { playbooks: [] }, isLoading: false, error: null });
    h.useChainWavePlaybook.mockReturnValue({ data: undefined, isLoading: false, isFetching: false, error: null });
    h.useChainWave.mockReturnValue({ data: makeWave(6), isLoading: false, isFetching: false, error: null });

    const { rerender } = render(
      <MemoryRouter>
        <ChainWave asof="2026-10-28" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );

    const cells = screen.getAllByTestId("cw-cell");
    const lastCell = cells[cells.length - 1];
    fireEvent.focus(lastCell);
    expect(screen.getByTestId("cw-focus").textContent).toContain("Core");

    // Shrink payload while focus/hover pointed at column 5 (now out of bounds for 2 columns)
    h.useChainWave.mockReturnValue({ data: makeWave(2), isLoading: false, isFetching: false, error: null });
    rerender(
      <MemoryRouter>
        <ChainWave asof="2026-10-28" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );
    expect(screen.getByTestId("cw-focus").textContent).toContain("Hover a cell");

    // Blur clears hover
    const newCells = screen.getAllByTestId("cw-cell");
    fireEvent.focus(newCells[0]);
    expect(screen.getByTestId("cw-focus").textContent).toContain("SPY");
    fireEvent.blur(newCells[0]);
    expect(screen.getByTestId("cw-focus").textContent).toContain("Hover a cell");
  });

  it("OverlapMap MapTab and moveFocus guard out-of-bounds focus and hover indices across payload shrinks", () => {
    const full = overlapFixture();
    expect(moveFocus(full, 99, "ArrowRight")).toBe(99);

    h.useOverlapMap.mockReturnValue({ isLoading: false, error: null, data: full });
    const { rerender } = render(<OverlapMap asof="2026-11-04" onSelectThesis={vi.fn()} />);

    // Hover card index 3 (Delta)
    fireEvent.mouseEnter(screen.getByTestId("om-bubble-3"));
    expect(screen.getByTestId("om-readout").textContent).toContain("Delta");

    // Shrink payload to only 2 cards while hoverCard is still 3
    const shrunk = scopeOverlapData(full, new Set([full.cards[0].thesis_id, full.cards[1].thesis_id]));
    h.useOverlapMap.mockReturnValue({ isLoading: false, error: null, data: shrunk });
    rerender(<OverlapMap asof="2026-10-01" onSelectThesis={vi.fn()} />);
    expect(screen.getByTestId("om-readout").textContent).toContain("Hover a bubble");
  });
});

describe("3. Episode scorecard drawer resets cleanly on asof scrub in record-week, your-calls, and results-wall", () => {
  it("RecordWeek closes scorecard drawer when asof changes", () => {
    const data = rwPayload([rwThesis({ episodes: [rwEp({ ticker: "TST1", security_id: "s-tst1", arm_date: "2026-12-01" })] })]);
    h.useRecordWeek.mockReturnValue({ data, error: null });

    const { rerender } = render(<RecordWeek asof="2026-12-03" onSelectThesis={vi.fn()} />);
    fireEvent.click(within(screen.getByTestId("rkw-sec-armed")).getByTestId("rkw-row"));
    expect(screen.getByTestId("mock-scorecard")).toHaveTextContent("TST1@2026-12-03");

    rerender(<RecordWeek asof="2026-12-02" onSelectThesis={vi.fn()} />);
    expect(screen.queryByTestId("mock-scorecard")).toBeNull();
  });

  it("YourCalls closes scorecard drawer when asof changes", () => {
    const data = ycResponse([
      ycThesis({ thesis_id: "t-1", name: "Alpha Card", episodes: [ycEp({ thesis_id: "t-1", ticker: "TST1", security_id: "s-tst1" })] }),
    ]);
    h.useYourCalls.mockReturnValue({ data, isLoading: false, error: null });

    const { rerender } = render(<YourCalls asof="2026-11-20" onSelectThesis={vi.fn()} />);
    fireEvent.click(within(screen.getByTestId("yc-section-needs")).getByTestId("yc-row"));
    expect(screen.getByTestId("mock-scorecard")).toHaveTextContent("TST1@2026-11-20");

    rerender(<YourCalls asof="2026-11-19" onSelectThesis={vi.fn()} />);
    expect(screen.queryByTestId("mock-scorecard")).toBeNull();
  });

  it("ResultsWall closes drawer on asof scrub and does not zombie-reopen when scrubbing back", () => {
    const data = {
      edition: { number: 0 },
      theses: [
        wallThesis("t-1", "Alpha Card", [
          wallEp({ ticker: "TST1", security_id: "s-tst1", exit_date: "2026-04-10", forward_return: 0.12, path: [100, 112] }),
        ]),
      ],
    };
    h.useResultsWall.mockReturnValue({ data, isLoading: false, error: null });

    const { rerender } = render(
      <MemoryRouter>
        <ResultsWall asof="2026-07-24" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );
    fireEvent.click(screen.getByTestId("rw-tile"));
    expect(screen.getByTestId("mock-scorecard")).toHaveTextContent("TST1@2026-07-24");

    // Scrub away and scrub back: drawer stays closed
    rerender(
      <MemoryRouter>
        <ResultsWall asof="2026-07-20" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("mock-scorecard")).toBeNull();

    rerender(
      <MemoryRouter>
        <ResultsWall asof="2026-07-24" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );
    expect(screen.queryByTestId("mock-scorecard")).toBeNull();
  });
});

describe("4. CockpitDashboard shows error state instead of BlueprintWizard on theses fetch failure", () => {
  it("renders error note and not BlueprintWizard when theses query errors with no ?thesis= param", () => {
    h.theses = { isLoading: false, isError: true, error: new Error("500"), data: undefined };
    render(
      <MemoryRouter initialEntries={["/dashboards/cockpit"]}>
        <CockpitDashboard asof="2026-10-28" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );
    expect(screen.getByText("Could not load theses.")).toBeInTheDocument();
    expect(screen.queryByTestId("blueprint-wizard")).toBeNull();
  });
});

describe("5. Idea Timeline dailyStateCounts exclusive end for non-current segments", () => {
  it("treats non-current segment end as exclusive and current segment end as inclusive", () => {
    const v = viewFor("all", { today: "2026-10-08", axis_start: "2026-10-01", axis_end: "2026-10-08" });
    const row = {
      thesis_id: "t-1",
      thesis_name: "Alpha Card",
      current_state: "armed",
      segments: [
        { start: "2026-10-01", end: "2026-10-05", state: "warming", verdict: "not_yet", days: 4, nights: 4, current: false, multi_row_nights: [], hatches: [] },
        { start: "2026-10-05", end: "2026-10-08", state: "armed", verdict: "core", days: 3, nights: 3, current: true, multi_row_nights: [], hatches: [] },
      ],
    } as unknown as IdeaTimelineRowOut;

    const counts = dailyStateCounts([row], v);
    const byIso = new Map(counts.map((c) => [c.iso, c]));
    expect(byIso.get("2026-10-04")).toMatchObject({ warming: 1, armed: 0 });
    expect(byIso.get("2026-10-05")).toMatchObject({ warming: 0, armed: 1 });
    expect(byIso.get("2026-10-08")).toMatchObject({ warming: 0, armed: 1 });
  });
});

describe("6. Record Timeline left-clipped episodes", () => {
  it("omits phantom armed bar and off-axis armUntil when de-arm happened before axis.startDay", () => {
    const clippedEp = {
      thesis_id: "t-1",
      security_id: "s-tst1",
      ticker: "TST1",
      company_name: "Devco Corp",
      arm_date: "2026-04-01",
      dearm_date: "2026-04-05",
      close_reason: "dearmed_other",
      status: "closed",
      matured: true,
      censored_start: false,
      ingest_flagged: false,
      exit_by: "2026-06-30",
      arm_until: "2026-04-12",
      is_headline: false,
      theme_armed: false,
      freeze_era: false,
      triggers_at_arm: [],
      risk_events: [],
      transitions: [],
      path: [],
      truncated: false,
      tape_behind_market: false,
      insufficient_prices: false,
    } as TimelineEpisode;

    const axis = buildAxis([clippedEp], "2026-12-01", "6");
    const g = geometry(clippedEp, axis);
    expect(g.segs).toEqual([{ kind: "window", from: dayNum("2026-06-01"), to: dayNum("2026-06-30") }]);
    expect(g.armUntil).toBeNull();
    expect(g.openLeft).toBe(true);
    expect(g.openReason).toBe("range");
  });
});

describe("7. Playbook filter consistency across market-map, overlap-map, and etfs", () => {
  it("Market Map buildTree with activePlaybook does not leak sibling Playbook groups", () => {
    const data = marketTwoCards();
    const sharedCardId = data.cards[0].thesis_id;
    const pb1 = makePlaybook("pb-1", "Playbook One", [sharedCardId]);
    const pb2 = makePlaybook("pb-2", "Playbook Two", [sharedCardId]);
    const scoped = {
      ...data,
      cards: data.cards.filter((c) => c.thesis_id === sharedCardId),
      memberships: data.memberships.filter((m) => m.thesis_id === sharedCardId),
    };
    const activeOnly = buildTree(scoped, { ...DEFAULT_OPTS, groupBy: "playbook" }, [pb1]);
    expect(activeOnly.roots.map((r) => r.label)).toEqual(["Playbook One"]);
    expect(activeOnly.roots.map((r) => r.label)).not.toContain(pb2.name);
  });

  it("OverlapMap scopes VennTab and SectorsTab to the selected Playbook", async () => {
    const full = overlapFixture();
    const pb1 = makePlaybook("pb-1", "Playbook One", [full.cards[0].thesis_id, full.cards[1].thesis_id]);
    setPlaybookState([pb1], "pb-1");
    h.useOverlapMap.mockReturnValue({ isLoading: false, error: null, data: full });

    render(<OverlapMap asof="2026-11-04" onSelectThesis={vi.fn()} />);

    // Sectors tab only renders the 2 cards in Playbook One
    await userEvent.click(screen.getByRole("tab", { name: "Sectors" }));
    const table = screen.getByTestId("om-grid");
    expect(within(table).getAllByRole("row")).toHaveLength(3); // 1 header + 2 Playbook cards
    expect(within(table).queryByText("Gamma")).toBeNull();

    // Venn tab only offers the 2 Playbook cards
    await userEvent.click(screen.getByRole("tab", { name: "Venn" }));
    expect(screen.getByRole("group", { name: "Venn diagram of Alpha, Beta" })).toBeInTheDocument();
  });

  it("Etfs scopes Panel 1 empty state and Panel 5 coverage stats to the selected Playbook", () => {
    const reading = (value: number | null, note: string | null = null) => ({ value, note });
    const data: EtfsOut = {
      asof: "2026-10-28",
      window: "1m",
      sessions: 2,
      dates: ["2026-10-26", "2026-10-27", "2026-10-28"],
      session_source: "benchmarks",
      live_cards: 4,
      cards_counted: 4,
      cards_not_yet_created: 0,
      roster_fallback_cards: 0,
      funds: 2,
      companies: 6,
      iwm: { available: true, reason: null, ret: 1.0 },
      compare: [
        {
          thesis_id: "t-a",
          thesis_name: "Alpha Card",
          security_id: "s-synetf",
          ticker: "SYNETF",
          fund_name: "Synthetic ETF",
          ret: 4,
          companies_ret: 2,
          diff: 2,
          companies: 3,
          priced: 3,
          unresolved: 0,
          sessions_flat: 0,
          bars: 22,
          bars_needed: 22,
          note: null,
          fund_points: [100, 102, 104],
          company_points: [100, 101, 102],
        },
        {
          thesis_id: "t-c",
          thesis_name: "Gamma Card",
          security_id: "s-etf2",
          ticker: "SYN2",
          fund_name: "Synthetic ETF Two",
          ret: 1,
          companies_ret: 1,
          diff: 0,
          companies: 2,
          priced: 2,
          unresolved: 0,
          sessions_flat: 0,
          bars: 22,
          bars_needed: 22,
          note: null,
          fund_points: [100, 100.5, 101],
          company_points: [100, 100.5, 101],
        },
      ],
      flows: [
        {
          security_id: "s-synetf",
          ticker: "SYNETF",
          name: null,
          cards: [{ thesis_id: "t-a", thesis_name: "Alpha Card", ticker: "SYNETF" }],
          flow_1w_usd: reading(1e6),
          flow_1w_pct: reading(1),
          flow_1m_usd: reading(2e6),
          flow_1m_pct: reading(2),
          filling_1w: false,
          filling_1m: false,
          samples: 30,
          first_sample: "2026-08-01",
          latest_sample: "2026-10-28",
          source: "fund-site",
        },
      ],
      sizes: [],
      trends: [],
      coverage: {
        cards_counted: 4,
        cards_with_fund: 2,
        funds: 2,
        without: [
          { thesis_id: "t-b", thesis_name: "Beta Card" },
          { thesis_id: "t-d", thesis_name: "Delta Card" },
        ],
        multi: [],
      },
      flagged_funds: [],
      flagged_companies: [],
      window_sessions: { "1w": 5, "1m": 21, "3m": 63 },
      cache: "hit",
      compute_ms: 10,
    };

    const pbMixed = makePlaybook("pb-mixed", "Playbook One", ["t-a", "t-b"]);
    const pbNoFunds = makePlaybook("pb-empty", "Playbook Two", ["t-b", "t-d"]);
    setPlaybookState([pbMixed, pbNoFunds], "pb-mixed");
    h.useEtfs.mockReturnValue({ data, isLoading: false, isFetching: false, error: null });

    const { rerender } = render(<Etfs asof="2026-10-28" onSelectThesis={vi.fn()} />);
    const cov = screen.getByTestId("et-panel-coverage");
    expect(within(cov).getByText("1 of 2 cards")).toBeInTheDocument();
    expect(within(cov).getByText("1 of 2 cards have a fund (1 fund).")).toBeInTheDocument();

    // Switch to Playbook with 0 ETF cards: Panel 1 shows filter-mismatch message, NOT flagged-price message
    setPlaybookState([pbMixed, pbNoFunds], "pb-empty");
    rerender(<Etfs asof="2026-10-28" onSelectThesis={vi.fn()} />);
    const compare = screen.getByTestId("et-panel-compare");
    expect(within(compare).getByText("No fund or card matches that filter.")).toBeInTheDocument();
    expect(within(compare).queryByText(/flagged price history/i)).toBeNull();
    expect(within(screen.getByTestId("et-panel-coverage")).getByText("0 of 2 cards")).toBeInTheDocument();
  });
});

describe("8. Invisible filter traps prevented in narrative-index, trigger-log, shared-names, and what-changed", () => {
  it("NarrativeIndex ignores stale stateFilter when payload drops to <=1 state", async () => {
    const makeNi = (
      states: Array<{ id: string; name: string; state: "incubating" | "warming" | "armed" | "managing" }>,
    ): NarrativeIndexOut => ({
      asof: "2026-10-28",
      window: "1y",
      include_silent: false,
      sessions: 2,
      dates: ["2026-10-27", "2026-10-28"],
      session_source: "benchmarks",
      live_cards: states.length,
      cards_counted: states.length,
      cards_not_yet_created: 0,
      silent_rows_left_out: 0,
      flagged_companies: 0,
      companies: 2,
      priced_companies: 2,
      unresolved_rows: 0,
      roster_fallback_cards: 0,
      benchmarks: [],
      cards: states.map((s) => ({
        thesis_id: s.id,
        thesis_name: s.name,
        state: s.state,
        created: "2026-10-27",
        created_in_window: true,
        created_base: "2026-10-27",
        names: 2,
        priced: 2,
        unresolved: 0,
        silent_left_out: 0,
        ret: 2.0,
        vs_spy: 1.0,
        since_created: 0.5,
        sessions_flat: 0,
        points: [100, 102],
        flagged: [],
      })),
      window_sessions: { "1m": 21, "3m": 63, "6m": 126, "1y": 252 },
      cache: "hit",
      compute_ms: 10,
    });

    h.useNarrativeIndex.mockReturnValue({
      data: makeNi([
        { id: "t-a", name: "Alpha Card", state: "armed" },
        { id: "t-b", name: "Beta Card", state: "warming" },
      ]),
      isLoading: false,
      isFetching: false,
      error: null,
    });
    h.useNarrativeCard.mockReturnValue({ data: undefined, isLoading: false, error: null });

    const { rerender } = render(<NarrativeIndex asof="2026-10-28" onSelectThesis={vi.fn()} />);
    await userEvent.click(within(screen.getByRole("group", { name: "Filter state" })).getByRole("button", { name: /Armed/ }));
    expect(screen.queryByRole("button", { name: "Beta Card" })).toBeNull();

    // Scrub asof to payload with only 1 state ("warming"): state filter group hides, Beta Card is visible
    h.useNarrativeIndex.mockReturnValue({
      data: makeNi([{ id: "t-b", name: "Beta Card", state: "warming" }]),
      isLoading: false,
      isFetching: false,
      error: null,
    });
    rerender(<NarrativeIndex asof="2026-10-01" onSelectThesis={vi.fn()} />);
    expect(screen.queryByRole("group", { name: "Filter state" })).toBeNull();
    expect(screen.getByRole("button", { name: "Beta Card" })).toBeInTheDocument();
  });

  it("TriggerLog prunes invisible role filter when switching to single-role payload", async () => {
    const entryRow = tlogRow("r-entry", { ticker: "TST1", role: "entry_trigger" });
    const riskRow = tlogRow("r-risk", { ticker: "TST2", role: "risk_signal", kind: "breakdown", grade: null });
    h.useTriggerLog.mockReturnValue({ data: tlogPage([entryRow, riskRow]), isLoading: false, isFetching: false, error: null });

    const { rerender } = render(<TriggerLog asof="2026-10-28" onSelectThesis={vi.fn()} />);
    await userEvent.click(screen.getByRole("button", { name: /^risk signal/ }));
    expect(screen.getAllByTestId("tlog-row")).toHaveLength(1);

    // Payload now has only entry triggers: Role chips hide, entryRow is visible (not trapped)
    h.useTriggerLog.mockReturnValue({ data: tlogPage([entryRow], { role: "entry" }), isLoading: false, isFetching: false, error: null });
    rerender(<TriggerLog asof="2026-10-28" onSelectThesis={vi.fn()} />);
    expect(screen.queryByRole("group", { name: "Role" })).toBeNull();
    expect(screen.getAllByTestId("tlog-row")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "TST1" })).toBeInTheDocument();
  });

  it("SharedNames ignores stale cardFilter when the selected card disappears from options", async () => {
    const makeSn = (includeBeta: boolean): SharedNamesOut => ({
      counting_only: false,
      live_cards: includeBeta ? 3 : 2,
      basket_rows: 10,
      silent_rows_left_out: 0,
      unresolved_rows: 0,
      companies: 4,
      names: [
        {
          security_id: "s-tst1",
          ticker: "TST1",
          name: "Devco Corp",
          card_count: 2,
          opposite_sides: false,
          cards: [
            { thesis_id: "t-a", thesis_name: "Alpha Card", ticker: "TST1", links: ["Core"], silent_link: null, context_role: null, counts: true },
            {
              thesis_id: includeBeta ? "t-b" : "t-c",
              thesis_name: includeBeta ? "Beta Card" : "Gamma Card",
              ticker: "TST1",
              links: ["Core"],
              silent_link: null,
              context_role: null,
              counts: true,
            },
          ],
        },
      ],
      pairs: [],
    });

    h.useSharedNames.mockReturnValue({ data: makeSn(true), isLoading: false, isFetching: false, error: null });
    const { rerender } = render(<SharedNames asof="2026-10-28" onSelectThesis={vi.fn()} />);

    await userEvent.selectOptions(screen.getByLabelText("Filter by card"), "t-b");
    expect(screen.getByText("TST1")).toBeInTheDocument();

    // Update payload so t-b is gone: TST1 remains visible instead of trapped empty
    h.useSharedNames.mockReturnValue({ data: makeSn(false), isLoading: false, isFetching: false, error: null });
    rerender(<SharedNames asof="2026-10-28" onSelectThesis={vi.fn()} />);
    expect(screen.getByText("TST1")).toBeInTheDocument();
  });

  it("WhatChanged ignores stale sectionFilter when that section has 0 items in new baseline", async () => {
    const makeWc = (withTriggers: boolean): WhatChangedOut => ({
      since: "last_night",
      since_date: null,
      latest: "2026-10-28",
      baseline: "2026-10-27",
      first_recorded: "2026-10-01",
      live_cards: 2,
      cards_with_change: 1,
      unrecorded: [],
      unreadable: [],
      baseline_unreadable: [],
      items: [
        {
          thesis_id: "t-a",
          thesis_name: "Alpha Card",
          section: "column_moves",
          change: "state",
          reconstructed: false,
          security_id: null,
          ticker: null,
          from_state: "warming",
          to_state: "armed",
          label: null,
          signal_kind: null,
          on: null,
          previous_on: null,
          days: null,
          source: null,
        },
        ...(withTriggers
          ? [
              {
                thesis_id: "t-a",
                thesis_name: "Alpha Card",
                section: "triggers" as const,
                change: "trigger_new" as const,
                reconstructed: false,
                security_id: "s-tst1",
                ticker: "TST1",
                from_state: null,
                to_state: null,
                label: "Synthetic trigger",
                signal_kind: "insider" as const,
                on: "2026-10-28",
                previous_on: null,
                days: null,
                source: null,
              },
            ]
          : []),
      ],
    });

    h.useWhatChanged.mockReturnValue({ data: makeWc(true), isLoading: false, isFetching: false, error: null });
    const { rerender } = render(<WhatChanged asof="2026-10-28" onSelectThesis={vi.fn()} />);

    await userEvent.click(screen.getByRole("button", { name: /Triggers/ }));
    expect(screen.queryByRole("heading", { name: /Column moves/ })).toBeNull();

    // New baseline has no triggers: Column moves is immediately visible again
    h.useWhatChanged.mockReturnValue({ data: makeWc(false), isLoading: false, isFetching: false, error: null });
    rerender(<WhatChanged asof="2026-10-28" onSelectThesis={vi.fn()} />);
    expect(screen.getByRole("heading", { name: /Column moves/ })).toBeInTheDocument();
  });
});

describe("9. TickerLookup async resolve race and IndicatorNumbers reset across tickers", () => {
  function Where() {
    const loc = useLocation();
    return <span data-testid="tl-loc">{loc.search}</span>;
  }

  it("drops stale fetchResolve response when a newer ticker is picked", async () => {
    let resolveSlow!: (v: { security_id: string; ticker: string } | null) => void;
    h.fetchResolve.mockImplementationOnce(
      () =>
        new Promise((res) => {
          resolveSlow = res;
        }),
    );
    h.useResolveTicker.mockReturnValue({ data: null, isLoading: false, error: null });
    h.useTickerLookup.mockReturnValue({ data: undefined, isLoading: false, isFetching: false, error: null });
    h.useTickerLookupPriceWindow.mockReturnValue({ data: undefined, isLoading: false, error: null });
    h.useIndicatorCatalog.mockReturnValue({ data: tlCatalog(), isLoading: false, error: null });
    h.useTickerLookupIndicators.mockImplementation((_asof: string, sid: string | null) => ({
      data: { ...tlIndicatorRead(), security_id: sid ?? TL_SID },
      isLoading: false,
      isFetching: false,
      error: null,
    }));

    render(
      <MemoryRouter initialEntries={["/dashboards/ticker-lookup"]}>
        <TickerLookup asof="2026-10-28" onSelectThesis={vi.fn()} />
        <Where />
      </MemoryRouter>,
    );

    const box = screen.getByRole("combobox", { name: "Ticker or company name" });
    await userEvent.type(box, "TST1{Enter}");

    // Before TST1 resolves, user picks TST2 via Enter with immediate resolve
    h.fetchResolve.mockResolvedValueOnce({ security_id: "s-tst2", ticker: "TST2" });
    await userEvent.clear(box);
    await userEvent.type(box, "TST2{Enter}");
    await waitFor(() => expect(screen.getByTestId("tl-loc").textContent).toBe("?t=TST2"));

    // Now the slow TST1 resolve finishes — it MUST NOT overwrite ?t=TST2
    await act(async () => {
      resolveSlow({ security_id: "s-tst1", ticker: "TST1" });
    });
    expect(screen.getByTestId("tl-loc").textContent).toBe("?t=TST2");
  });

  it("remounts IndicatorNumbers when switching securityId so invalid text never leaks", async () => {
    const dataA = tlPayload({ identity: { ...tlPayload().identity, security_id: TL_SID, ticker: "TST1" } });
    const dataB = tlPayload({ identity: { ...tlPayload().identity, security_id: "s-tst2", ticker: "TST2" } });

    h.useResolveTicker.mockImplementation((t: string | null) => ({
      data: t === "TST2" ? { security_id: "s-tst2", ticker: "TST2", name: "Acme Co", matched: "ticker" } : { security_id: TL_SID, ticker: "TST1", name: "Devco", matched: "ticker" },
      isLoading: false,
      error: null,
    }));
    h.useTickerLookup.mockImplementation((_asof: string, sid: string | null) => ({
      data: sid === "s-tst2" ? dataB : dataA,
      isLoading: false,
      isFetching: false,
      error: null,
    }));
    h.useTickerLookupPriceWindow.mockReturnValue({ data: undefined, isLoading: false, error: null });
    h.useIndicatorCatalog.mockReturnValue({ data: tlCatalog(), isLoading: false, error: null });
    h.useTickerLookupIndicators.mockImplementation((_asof: string, sid: string | null) => ({
      data: { ...tlIndicatorRead(), security_id: sid ?? TL_SID },
      isLoading: false,
      isFetching: false,
      error: null,
    }));

    render(
      <MemoryRouter initialEntries={["/dashboards/ticker-lookup?t=TST1"]}>
        <TickerLookup asof="2026-10-28" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );

    // Open Numbers disclosure, enter invalid text on the first parameter input, verify range error appears
    await userEvent.click(screen.getByText("Numbers"));
    const firstInput = within(screen.getByTestId("tl-numbers")).getAllByRole("textbox")[0];
    await userEvent.clear(firstInput);
    await userEvent.type(firstInput, "not-a-number");
    fireEvent.blur(firstInput);
    expect(firstInput).toHaveValue("not-a-number");
    expect(screen.getByTestId("tl-num-range")).toBeInTheDocument();

    // Switch ticker to TST2 via search box: IndicatorNumbers remounts cleanly (collapsed, no stale text/error)
    h.fetchResolve.mockResolvedValueOnce({ security_id: "s-tst2", ticker: "TST2" });
    const box = screen.getByRole("combobox", { name: "Ticker or company name" });
    await userEvent.clear(box);
    await userEvent.type(box, "TST2{Enter}");
    await waitFor(() =>
      expect(within(screen.getByRole("region", { name: "Identity" })).getByText("TST2")).toBeInTheDocument(),
    );

    await userEvent.click(screen.getByText("Numbers"));
    const freshInput = within(screen.getByTestId("tl-numbers")).getAllByRole("textbox")[0];
    expect(freshInput).not.toHaveValue("not-a-number");
    expect(screen.queryByTestId("tl-num-range")).toBeNull();
  });
});

describe("10. Five isolated fixes", () => {
  it("FundamentalsMultiples resets Body state when asof changes on the same card", () => {
    const p1 = fmPayload({ asof: "2026-10-28" });
    const p2 = fmPayload({ asof: "2026-10-21" });
    h.useMultiplesCards.mockReturnValue({ data: FM_CARDS, isLoading: false, error: null });
    h.useFundamentalsMultiples.mockReturnValue({ data: p1, isLoading: false, isFetching: false, error: null });

    const { rerender } = render(<FundamentalsMultiples asof="2026-10-28" onSelectThesis={vi.fn()} />);
    const cells = screen.getAllByTestId("fm-cell");
    fireEvent.focus(cells[0]);
    expect(screen.getByTestId("fm-readout").textContent).not.toContain("Hover a chart");

    h.useFundamentalsMultiples.mockReturnValue({ data: p2, isLoading: false, isFetching: false, error: null });
    rerender(<FundamentalsMultiples asof="2026-10-21" onSelectThesis={vi.fn()} />);
    expect(screen.getByTestId("fm-readout").textContent).toContain("Hover a bar for the filing behind it");
  });

  it("hotView puts blank risk rows (risk_kinds: []) last when sorting Risk ascending", () => {
    const r0 = hotRow({ key: "k0", ticker: "TST1", risk_kinds: [] });
    const r1 = hotRow({ key: "k1", ticker: "TST2", risk_kinds: ["breakdown"] });
    const r2 = hotRow({ key: "k2", ticker: "ACME", risk_kinds: ["breakdown", "dilution_risk"] });
    const sorted = sortHotRows([r0, r2, r1], { key: "risk", dir: "asc" }, new Map());
    expect(sorted.map((r) => r.ticker)).toEqual(["TST2", "ACME", "TST1"]);
  });

  it("FilingStream carries ?asof= into Admin › Insider amendments link on expanded 4/A rows", async () => {
    const streamData: FilingStreamOut = {
      asof: "2026-10-28",
      thesis_id: "t-a",
      thesis_name: "Alpha Card",
      days: 90,
      window_start: "2026-07-30",
      clock: "public",
      roster_fallback: false,
      links_today: 1,
      basket_rows: 1,
      silent_rows: 0,
      unresolved: [],
      links: [{ key: "link:Core", label: "Core", kind: "link", names: 1 }],
      roles: [],
      names: [{ key: "s-tst1", ticker: "TST1", security_id: "s-tst1", links: ["Core"], role: null, silent: false, rows: 1 }],
      groups: [
        {
          date: "2026-10-28",
          routine: 0,
          rows: [
            {
              key: "k-4a",
              security_id: "s-tst1",
              ticker: "TST1",
              kind: "form4a",
              form: "4/A",
              date: "2026-10-28",
              headline: "4/A amendment on TST1",
              detail: ["Corrects row 1"],
              url: null,
              accession: "0000000001-26-000001",
              tags: [],
              routine: false,
              fold: null,
              usd: null,
              links: ["Core"],
              role: null,
              silent: false,
            },
          ],
        },
      ],
      counts: {
        rows: 1,
        by_kind: [{ kind: "form4a", rows: 1 }],
        form4_purchases: 0,
        routine: 0,
        not_listed: 0,
      } as FilingStreamOut["counts"],
      not_listed: [],
      routine_cap: 200,
      windows: [30, 90, 365],
      cache: "hit",
      compute_ms: 5,
    };

    h.useFilingStreamCards.mockReturnValue({
      data: {
        asof: "2026-10-28",
        live_cards: 1,
        not_yet_created: 0,
        cards: [{ thesis_id: "t-a", name: "Alpha Card", links: 1 }],
        cache: "hit",
        compute_ms: 5,
      },
      isLoading: false,
      error: null,
    });
    h.useFilingStream.mockReturnValue({ data: streamData, isLoading: false, isFetching: false, error: null });

    render(
      <MemoryRouter initialEntries={["/dashboards/filing-stream?asof=2026-10-28"]}>
        <FilingStream asof="2026-10-28" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );

    await userEvent.click(screen.getByRole("button", { name: /4\/A amendment on TST1/ }));
    expect(screen.getByRole("link", { name: "Admin › Insider amendments" })).toHaveAttribute(
      "href",
      "/admin/insiders?asof=2026-10-28",
    );
  });

  it("Landing GroupRow does not toggle when Enter is pressed on nested Open in Cockpit button", () => {
    const landingData: LandingOut = {
      asof: "2026-10-28",
      group_by: "card",
      include_silent: false,
      min_priced: 1,
      rising_mult: 1.2,
      stale_gap_days: 10,
      live_cards: 1,
      cards_counted: 1,
      cards_not_yet_created: 0,
      roster_fallback_cards: 0,
      basket_rows: 1,
      companies: 1,
      priced_companies: 1,
      no_tape_companies: 0,
      stale_tape_companies: 0,
      unresolved_rows: 0,
      silent_rows_left_out: 0,
      windows: [
        { key: "1d", bars: 1 },
        { key: "7d", bars: 7 },
        { key: "30d", bars: 30 },
        { key: "90d", bars: 90 },
      ],
      cache: "hit",
      compute_ms: 5,
      flagged: [],
      groups: [
        {
          key: "t-a",
          link: null,
          thesis_id: "t-a",
          thesis_name: "Alpha Card",
          business_type: null,
          supersector: null,
          names: 1,
          priced: 1,
          flagged: 0,
          windows: (["1d", "7d", "30d", "90d"] as const).map((key) => ({
            key,
            range_median: 50,
            range_n: 1,
            split: { accumulation: 1, thin_rally: 0, distribution: 0, rest: 0, flat: 0, unread: 0 },
            up_down_median: 1.2,
            up_down_n: 1,
          })),
          members: [
            {
              security_id: "s-tst1",
              ticker: "TST1",
              cards: [{ thesis_id: "t-a", thesis_name: "Alpha Card", ticker: "TST1", links: ["Core"] }],
              priced: true,
              not_priced: null,
              last_bar: "2026-10-28",
              flag: null,
              windows: (["1d", "7d", "30d", "90d"] as const).map((key) => ({
                key,
                ret: 1.0,
                range_pos: 50,
                vol_ratio: 1.2,
                quadrant: "accumulation",
                up_down: 1.2,
              })),
            },
          ],
        },
      ],
    };
    h.useLanding.mockReturnValue({ data: landingData, isLoading: false, isFetching: false, error: null });

    render(<Landing asof="2026-10-28" onSelectThesis={vi.fn()} />);
    const openBtn = screen.getByRole("button", { name: "Open Alpha Card in Cockpit" });
    const row = openBtn.closest("tr")!;
    expect(row).toHaveAttribute("aria-expanded", "false");

    // Pressing Enter on the nested button must NOT toggle the row
    fireEvent.keyDown(openBtn, { key: "Enter" });
    expect(row).toHaveAttribute("aria-expanded", "false");

    // Pressing Enter on the row itself DOES toggle it
    fireEvent.keyDown(row, { key: "Enter" });
    expect(row).toHaveAttribute("aria-expanded", "true");
  });

  it("ChainMap and ChainWave report hits.length (0 matches) when query misses the selected card", async () => {
    const cards = [
      { thesis_id: "t-a", name: "Alpha Card", links: 2 },
      { thesis_id: "t-b", name: "Beta Card", links: 2 },
    ];
    h.useChainMapCards.mockReturnValue({ data: { cards }, isLoading: false, error: null });
    h.useChainMap.mockReturnValue({ data: undefined, isLoading: true, isFetching: true, error: null });

    const { unmount } = render(<ChainMap asof="2026-10-28" onSelectThesis={vi.fn()} />);
    await userEvent.type(screen.getByRole("searchbox", { name: "Find a card" }), "zzznomatch");
    expect(screen.getByText("0 matches of 2")).toBeInTheDocument();
    unmount();

    h.useChainWaveCards.mockReturnValue({ data: { cards }, isLoading: false, error: null });
    h.useChainWavePlaybooks.mockReturnValue({ data: { playbooks: [] }, isLoading: false, error: null });
    h.useChainWavePlaybook.mockReturnValue({ data: undefined, isLoading: false, isFetching: false, error: null });
    h.useChainWave.mockReturnValue({ data: undefined, isLoading: true, isFetching: true, error: null });

    render(
      <MemoryRouter>
        <ChainWave asof="2026-10-28" onSelectThesis={vi.fn()} />
      </MemoryRouter>,
    );
    await userEvent.type(screen.getByRole("searchbox", { name: "Find a card" }), "zzznomatch");
    expect(screen.getByText("0 matches of 2")).toBeInTheDocument();
  });
});
