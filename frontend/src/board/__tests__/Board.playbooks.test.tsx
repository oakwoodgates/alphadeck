import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

const fx = vi.hoisted(() => ({
  theses: [] as unknown[],
  playbooks: [] as unknown[],
  unseenCounts: {} as Record<string, number>,
}));

vi.mock("../../api/hooks", () => ({
  useTheses: () => ({ data: fx.theses, isLoading: false, error: null }),
  useDataFlags: () => ({ data: undefined }),
  useCalls: (subjects: { id: string }[]) =>
    subjects.map(({ id }) => ({
      data: {
        thesis_id: id,
        asof: "2026-07-11",
        state: "incubating",
        verdict: "not_yet",
        key_conviction: { turned: false, detail: "" },
        key_confirmation: { turned: false, detail: "" },
        armed_members: [],
        watch_members: [],
      },
      isLoading: false,
    })),
  useSetArchived: () => ({ mutate: vi.fn(), isPending: false }),
  useSetMetaIndex: () => ({ mutate: vi.fn(), isPending: false }),
}));

vi.mock("../../api/buildHooks", () => ({
  usePlaybooks: () => ({ data: fx.playbooks, isLoading: false, error: null }),
  useInboxCounts: () => ({
    data: { counts: fx.unseenCounts, unseen_counts: fx.unseenCounts },
    isLoading: false,
    error: null,
  }),
}));

import { Board } from "../Board";

beforeEach(() => {
  fx.theses = [
    { id: "t-a", name: "Uranium Miners", ticker: null, basket_size: 4, narrative: "n", archived: false },
    { id: "t-b", name: "Solar Inverters", ticker: null, basket_size: 3, narrative: "n", archived: false },
  ];
  fx.playbooks = [];
  fx.unseenCounts = {};
});

function SearchEcho() {
  const loc = useLocation();
  return <div data-testid="loc-search">{loc.search}</div>;
}

describe("Board — Playbook filter strip, URL sync & card tags (WB#3)", () => {
  it("hides the Playbook filter strip when there are no Playbooks and hides Inbox tags when 0", () => {
    render(
      <MemoryRouter>
        <Board asof="2026-07-11" onSelect={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.queryByText("All cards")).toBeNull();
    expect(screen.queryByText(/Inbox/)).toBeNull();
  });

  it("renders the Playbook filter strip with member count, filters cards, syncs ?playbook=, and links to /playbooks", async () => {
    const user = userEvent.setup();
    fx.playbooks = [
      {
        id: "pb-1",
        name: "AI Power Playbook",
        narrative: "",
        archived: false,
        total_inbox_count: 2,
        total_unseen_inbox: 2,
        cards: [{ thesis_id: "t-a", name: "Uranium Miners", position: 0, state: "incubating" }],
      },
    ];
    fx.unseenCounts = { "t-a": 3, "t-b": 0 };

    render(
      <MemoryRouter initialEntries={["/"]}>
        <Board asof="2026-07-11" onSelect={() => {}} />
        <SearchEcho />
      </MemoryRouter>,
    );

    expect(screen.getByText("Uranium Miners")).toBeInTheDocument();
    expect(screen.getByText("Solar Inverters")).toBeInTheDocument();
    expect(screen.getByText("Inbox 3")).toBeInTheDocument();
    expect(screen.queryByText("Open Playbook →")).toBeNull();
    expect(screen.getByRole("link", { name: "All playbooks →" })).toHaveAttribute(
      "href",
      "/playbooks?asof=2026-07-11",
    );

    // Pill displays Playbook name + member count
    const pill = screen.getByRole("button", { name: /AI Power Playbook\s+1/ });
    await user.click(pill);
    expect(screen.getByText("Uranium Miners")).toBeInTheDocument();
    expect(screen.queryByText("Solar Inverters")).toBeNull();
    expect(screen.getByTestId("loc-search")).toHaveTextContent("?playbook=pb-1");

    const openLink = screen.getByRole("link", { name: "Open Playbook →" });
    expect(openLink).toHaveAttribute("href", expect.stringMatching(/^\/playbooks\/pb-1/));

    await user.click(screen.getByRole("button", { name: "All cards" }));
    expect(screen.getByText("Solar Inverters")).toBeInTheDocument();
    expect(screen.getByTestId("loc-search")).toHaveTextContent("");
  });

  it("restores Playbook selection from ?playbook= and filters when clicking a quiet Playbook tag on a card", async () => {
    const user = userEvent.setup();
    fx.playbooks = [
      {
        id: "pb-1",
        name: "AI Power Playbook",
        narrative: "",
        archived: false,
        total_inbox_count: 0,
        total_unseen_inbox: 0,
        cards: [{ thesis_id: "t-a", name: "Uranium Miners", position: 0, state: "incubating" }],
      },
    ];

    const { unmount } = render(
      <MemoryRouter initialEntries={["/?playbook=pb-1"]}>
        <Board asof="2026-07-11" onSelect={() => {}} />
      </MemoryRouter>,
    );
    expect(screen.getByText("Uranium Miners")).toBeInTheDocument();
    expect(screen.queryByText("Solar Inverters")).toBeNull();
    unmount();

    render(
      <MemoryRouter initialEntries={["/"]}>
        <Board asof="2026-07-11" onSelect={() => {}} />
        <SearchEcho />
      </MemoryRouter>,
    );
    expect(screen.getByText("Solar Inverters")).toBeInTheDocument();
    const cardTag = screen.getByRole("button", { name: "AI Power Playbook" });
    await user.click(cardTag);
    expect(screen.queryByText("Solar Inverters")).toBeNull();
    expect(screen.getByTestId("loc-search")).toHaveTextContent("?playbook=pb-1");
  });
});
