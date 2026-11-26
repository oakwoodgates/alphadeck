import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

// A brand-new workspace has zero cards: GET /theses answers 200 with []. The Board must say so quietly and
// point at Build (+ New thesis), never read as an error.
const h = vi.hoisted(() => ({
  thesesQ: { data: [] as unknown[], isLoading: false, error: null as unknown },
}));

vi.mock("../../api/hooks", () => ({
  useTheses: () => h.thesesQ,
  useDataFlags: () => ({ data: undefined }),
  useCalls: () => [],
  useSetArchived: () => ({ mutate: vi.fn(), isPending: false }),
  useSetMetaIndex: () => ({ mutate: vi.fn(), isPending: false }),
}));

import { Board } from "../Board";

const noop = () => {};

beforeEach(() => {
  h.thesesQ = { data: [], isLoading: false, error: null };
});

describe("Board — an empty workspace", () => {
  it("shows one quiet note linking Build (+ New thesis), and no error", () => {
    render(
      <MemoryRouter>
        <Board asof="2026-07-11" onSelect={noop} />
      </MemoryRouter>,
    );
    expect(screen.getByText(/No cards yet\./)).toBeInTheDocument();
    const link = screen.getByRole("link", { name: /Build/ });
    expect(link).toHaveAttribute("href", "/dashboards/cockpit?tab=build&new=1");
    expect(screen.queryByText(/API not reachable/)).toBeNull();
    expect(screen.getByText("Decision Queue")).toBeInTheDocument();
  });

  it("does not show the note while the list is still loading", () => {
    h.thesesQ = { data: [], isLoading: true, error: null };
    render(
      <MemoryRouter>
        <Board asof="2026-07-11" onSelect={noop} />
      </MemoryRouter>,
    );
    expect(screen.queryByText(/No cards yet\./)).toBeNull();
  });

  it("does not show the note when cards exist", () => {
    h.thesesQ = {
      data: [{ id: "t-1", name: "one", ticker: null, basket_size: 1, narrative: "n", archived: false, meta_index: false }],
      isLoading: false,
      error: null,
    };
    render(
      <MemoryRouter>
        <Board asof="2026-07-11" onSelect={noop} />
      </MemoryRouter>,
    );
    expect(screen.queryByText(/No cards yet\./)).toBeNull();
  });
});
