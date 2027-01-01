import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { PlaybookDetailOut, PlaybookListItemOut } from "../../api/buildHooks";

const h = vi.hoisted(() => ({
  listData: [] as PlaybookListItemOut[],
  detailData: undefined as PlaybookDetailOut | undefined,
  detailLoading: false,
  detailFetching: false,
  detailPlaceholder: false,
  createMutateAsync: vi.fn(),
  updateMutateAsync: vi.fn(),
  archiveMutate: vi.fn(),
  thesesData: [
    { id: "t-1", name: "Grid Transformers", archived: false },
    { id: "t-2", name: "Uranium Fuel", archived: false },
  ],
}));

vi.mock("../../api/buildHooks", () => ({
  usePlaybooks: () => ({ data: h.listData, isLoading: false, isError: false, error: null }),
  usePlaybookDetail: () => ({
    data: h.detailData,
    isLoading: h.detailLoading,
    isFetching: h.detailFetching,
    isPlaceholderData: h.detailPlaceholder,
    isError: false,
    error: null,
  }),
  useCreatePlaybook: () => ({
    mutateAsync: h.createMutateAsync,
    isPending: false,
    error: null,
  }),
  useUpdatePlaybook: () => ({
    mutateAsync: h.updateMutateAsync,
    isPending: false,
    error: null,
  }),
  useArchivePlaybook: () => ({
    mutate: h.archiveMutate,
    isPending: false,
    isError: false,
    error: null,
  }),
}));

vi.mock("../../api/hooks", () => ({
  useTheses: () => ({ data: h.thesesData }),
}));

import { PlaybooksPage } from "../PlaybooksPage";

const sampleDetail: PlaybookDetailOut = {
  id: "pb-1",
  name: "AI Power & Grid Rotation",
  narrative: "Capital rotates from utilities to grid bottlenecks to nuclear pure-plays.",
  archived: false,
  asof: "2026-05-10",
  created_at: "2026-01-01T00:00:00Z",
  updated_at: "2026-05-10T00:00:00Z",
  total_inbox_count: 5,
  total_unseen_inbox: 2,
  cards: [
    {
      thesis_id: "t-2",
      name: "Uranium Fuel",
      state: "armed",
      verdict: "core_entry",
      grade: "core",
      position: 1,
      role_note: "Bottleneck",
      voting_count: 9,
      silent_count: 2,
      etf_count: 1,
      unmatched_count: 0,
      inbox_count: 3,
      inbox_unseen_count: 1,
      return_1w: 4.5,
      return_1m: 14.2,
      unpriced_1w_count: 0,
      unpriced_1m_count: 0,
      armed_count: 4,
      archived: false,
    },
    {
      thesis_id: "t-1",
      name: "Grid Transformers",
      state: "warming",
      verdict: "not_yet",
      grade: null,
      position: 0,
      role_note: "Lead liquidity",
      voting_count: 12,
      silent_count: 1,
      etf_count: 1,
      unmatched_count: 0,
      inbox_count: 2,
      inbox_unseen_count: 1,
      return_1w: 1.2,
      return_1m: 8.1,
      unpriced_1w_count: 0,
      unpriced_1m_count: 0,
      armed_count: 1,
      archived: false,
    },
  ],
  universe: [
    {
      security_id: "sec-1",
      ticker: "GEV",
      name: "GE Vernova",
      sector: "Electrical Equipment",
      business_type: "industrials_machinery",
      instrument_kind: "equity",
      latest_price: 342.5,
      return_1w: 2.1,
      return_1m: 11.5,
      confirmed_purity_pct: 65,
      cards: [
        { thesis_id: "t-1", thesis_name: "Grid Transformers", segment: "Switchgear", silent: false },
        { thesis_id: "t-2", thesis_name: "Uranium Fuel", segment: "Context", silent: true },
      ],
    },
    {
      security_id: "sec-2",
      ticker: "CCJ",
      name: "Cameco Corp",
      sector: "Metal Mining",
      business_type: "miner",
      instrument_kind: "equity",
      latest_price: 54.0,
      return_1w: 5.2,
      return_1m: 16.4,
      confirmed_purity_pct: 82,
      cards: [{ thesis_id: "t-2", thesis_name: "Uranium Fuel", segment: "Miners", silent: false }],
    },
  ],
  etf_sleeves: [
    {
      security_id: "etf-1",
      ticker: "URA",
      name: "Global X Uranium ETF",
      latest_price: 31.2,
      return_1w: 3.1,
      return_1m: 9.8,
      cards: [{ thesis_id: "t-2", thesis_name: "Uranium Fuel", segment: "ETFs", silent: true }],
    },
  ],
  catalysts: [
    {
      catalyst_id: "cat-1",
      thesis_id: "t-2",
      thesis_name: "Uranium Fuel",
      label: "DOE HALEU contract award",
      kind: "policy",
      when_date: "2026-06-15",
      when_label: null,
      counts: true,
      grade: "core",
    },
  ],
};

describe("PlaybooksPage — rotation strip, combined universe, and CRUD", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    h.detailLoading = false;
    h.detailFetching = false;
    h.detailPlaceholder = false;
    h.listData = [
      {
        id: "pb-1",
        name: "AI Power & Grid Rotation",
        narrative: sampleDetail.narrative,
        archived: false,
        created_at: sampleDetail.created_at,
        updated_at: sampleDetail.updated_at,
        total_inbox_count: 5,
        total_unseen_inbox: 2,
        cards: sampleDetail.cards,
      },
    ];
    h.detailData = sampleDetail;
  });

  it("renders ordered Cross-Card Rotation Strip, Combined Universe, ETF Sleeves, and Catalysts", async () => {
    const user = userEvent.setup();
    const onSelectThesis = vi.fn();

    render(
      <PlaybooksPage
        playbookId="pb-1"
        asof="2026-05-10"
        onSelectThesis={onSelectThesis}
      />,
    );

    // Rotation strip sorts by position: Grid Transformers (pos 0) before Uranium Fuel (pos 1)
    const strip = screen.getByTestId("playbook-rotation-strip");
    const tiles = strip.querySelectorAll("[data-testid^='pb-card-']");
    expect(tiles).toHaveLength(2);
    expect(tiles[0]).toHaveTextContent("Grid Transformers");
    expect(tiles[0]).toHaveTextContent("Lead liquidity");
    expect(tiles[0]).toHaveTextContent("+1.2%");
    expect(tiles[0]).not.toHaveTextContent("+120.0%");
    expect(tiles[0]).toHaveTextContent("+8.1%");
    expect(tiles[1]).toHaveTextContent("Uranium Fuel");
    expect(tiles[1]).toHaveTextContent("Bottleneck");
    expect(tiles[1]).toHaveTextContent("Armed");
    expect(tiles[1]).toHaveTextContent("+14.2%");

    // Clicking Inbox badge opens Build tab; clicking tile opens Monitor tab
    await user.click(within(tiles[1] as HTMLElement).getByRole("button", { name: /Inbox \(3\)/i }));
    expect(onSelectThesis).toHaveBeenCalledWith("t-2", "build");

    await user.click(tiles[0]);
    expect(onSelectThesis).toHaveBeenCalledWith("t-1", "monitor");

    // Combined Deduped Universe filters cleanly
    const universe = screen.getByTestId("playbook-universe");
    expect(within(universe).getByText("GEV")).toBeInTheDocument();
    expect(within(universe).getByText("CCJ")).toBeInTheDocument();
    await user.type(within(universe).getByLabelText("Filter combined universe"), "CCJ");
    expect(within(universe).queryByText("GEV")).not.toBeInTheDocument();
    expect(within(universe).getByText("CCJ")).toBeInTheDocument();

    // Combined ETF sleeves & Catalyst calendar
    expect(screen.getByTestId("playbook-etfs")).toHaveTextContent("URA");
    expect(screen.getByTestId("playbook-catalysts")).toHaveTextContent("DOE HALEU contract award");
  });

  it("says what it leaves out, and nothing when nothing is left out", () => {
    const { unmount } = render(<PlaybooksPage playbookId="pb-1" />);
    expect(screen.queryByTestId("playbook-left-out")).not.toBeInTheDocument();
    expect(screen.getByTestId("pb-card-t-2")).not.toHaveTextContent(/not matched|leaves out/);
    unmount();

    h.detailData = {
      ...sampleDetail,
      cards: (sampleDetail.cards ?? []).map((c) =>
        c.thesis_id === "t-2" ? { ...c, unmatched_count: 1, unpriced_1m_count: 2 } : c,
      ),
      left_out: [{ thesis_id: "t-2", thesis_name: "Uranium Fuel", ticker: "NOID" }],
    };
    render(<PlaybooksPage playbookId="pb-1" />);
    expect(screen.getByTestId("playbook-left-out")).toHaveTextContent(
      "1 left out of this list and the ETF sleeves, not matched to a company in the company list: NOID (Uranium Fuel)",
    );
    expect(screen.getByTestId("pb-card-t-2")).toHaveTextContent(
      "1 not matched to a company · 1M leaves out 2 of 9 with no price that far back",
    );
  });

  it("creates a new Playbook with ordered cards and role notes from the index", async () => {
    const user = userEvent.setup();
    const onOpenPlaybook = vi.fn();
    h.createMutateAsync.mockResolvedValue({ ...sampleDetail, id: "pb-created", name: "Nuclear Chain" });

    render(<PlaybooksPage onOpenPlaybook={onOpenPlaybook} />);

    expect(screen.getByTestId("pb-tile-pb-1")).toHaveTextContent("AI Power & Grid Rotation");

    await user.click(screen.getByRole("button", { name: /\+ New Playbook/i }));
    await user.type(screen.getByLabelText("Playbook title"), "Nuclear Chain");
    await user.selectOptions(screen.getByLabelText("Add card to playbook"), "t-1");
    await user.click(screen.getByRole("button", { name: /\+ Add card/i }));
    await user.selectOptions(screen.getByLabelText("Add card to playbook"), "t-2");
    await user.click(screen.getByRole("button", { name: /\+ Add card/i }));

    // Reorder second card up to position 0
    await user.click(screen.getByRole("button", { name: /Move card 2 up/i }));
    await user.type(screen.getByLabelText("Role note for Uranium Fuel"), "First mover");

    await user.click(screen.getByRole("button", { name: /Create Playbook/i }));

    await waitFor(() => expect(h.createMutateAsync).toHaveBeenCalledTimes(1));
    expect(h.createMutateAsync).toHaveBeenCalledWith({
      name: "Nuclear Chain",
      narrative: "",
      cards: [
        { thesis_id: "t-2", position: 0, role_note: "First mover" },
        { thesis_id: "t-1", position: 1, role_note: null },
      ],
    });
    expect(onOpenPlaybook).toHaveBeenCalledWith("pb-created");
  });

  it("shows loading state instead of stale previous Playbook detail when switching Playbooks", () => {
    const { rerender } = render(<PlaybooksPage playbookId="pb-1" asof="2026-05-10" />);
    expect(screen.getByTestId("playbook-detail")).toHaveTextContent("AI Power & Grid Rotation");

    // Simulate TanStack Query keepPreviousData: pb-2 is fetching while data still holds pb-1.
    h.detailData = sampleDetail;
    h.detailLoading = false;
    h.detailFetching = true;
    h.detailPlaceholder = true;

    rerender(<PlaybooksPage playbookId="pb-2" asof="2026-05-10" />);

    expect(screen.getByText(/Loading Playbook roll-up/i)).toBeInTheDocument();
    expect(screen.queryByTestId("playbook-detail")).not.toBeInTheDocument();
    expect(screen.queryByText("AI Power & Grid Rotation")).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Edit Playbook/i })).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Archive$/i })).not.toBeInTheDocument();
  });

  it("resets universeQuery when switching to another Playbook", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<PlaybooksPage playbookId="pb-1" asof="2026-05-10" />);

    const input = screen.getByLabelText("Filter combined universe") as HTMLInputElement;
    await user.type(input, "TESTFILTER");
    expect(input.value).toBe("TESTFILTER");

    const secondDetail: PlaybookDetailOut = {
      ...sampleDetail,
      id: "pb-2",
      name: "Test Playbook Beta",
      universe: [
        {
          security_id: "sec-beta",
          ticker: "ZRBX",
          name: "Synthetic Beta Corp",
          sector: "Industrials",
          business_type: "industrials_machinery",
          instrument_kind: "equity",
          latest_price: 42.0,
          return_1w: 1.5,
          return_1m: 6.0,
          confirmed_purity_pct: 70,
          cards: [{ thesis_id: "t-1", thesis_name: "Test Card A", segment: "Core", silent: false }],
        },
      ],
    };
    h.detailData = secondDetail;

    rerender(<PlaybooksPage playbookId="pb-2" asof="2026-05-10" />);

    const nextInput = screen.getByLabelText("Filter combined universe") as HTMLInputElement;
    expect(nextInput.value).toBe("");
    expect(within(screen.getByTestId("playbook-universe")).getByText("ZRBX")).toBeInTheDocument();
  });
});
