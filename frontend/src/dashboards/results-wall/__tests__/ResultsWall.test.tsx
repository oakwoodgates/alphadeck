import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import ResultsWall from "../ResultsWall";
import { ep, thesis } from "./fixtures";

const h = vi.hoisted(() => ({ hook: vi.fn(), record: vi.fn() }));
vi.mock("../useResultsWall", () => ({ useResultsWall: h.hook }));
vi.mock("../../../api/hooks", async (orig) => ({ ...(await orig<typeof import("../../../api/hooks")>()), useRecordStart: h.record }));
vi.mock("../../../scoreboard/EpisodeScorecard", () => ({
  EpisodeScorecard: ({ ep: e, thesisName }: { ep: { ticker: string }; thesisName?: string }) => (
    <div data-testid="scorecard">
      {e.ticker} in {thesisName}
    </div>
  ),
}));
vi.mock("../../CompanyDrawer", () => ({
  CompanyDrawer: ({ selection }: { selection: { nameKey: string } }) => <div data-testid="company-drawer">{selection.nameKey}</div>,
}));

const data = {
  edition: { number: 0 },
  theses: [
    thesis("a", "Alpha", [
      ep({ ticker: "UPP", security_id: "s1", exit_date: "2026-04-10", forward_return: 0.12, path: [100, 112] }),
      ep({ ticker: "DWN", security_id: "s2", exit_date: "2026-04-01", forward_return: -0.8, path: [100, 40, 20] }),
      ep({ ticker: "CEN", security_id: "s3", exit_date: "2026-03-01", censored_start: true }),
      ep({ ticker: "NOB", security_id: "s4", exit_date: "2026-02-01", insufficient_prices: true, path: [], forward_return: null, entry_close: null }),
      ep({ ticker: "RUN", security_id: "s5", status: "open", matured: false }),
    ]),
    thesis("b", "Beta", [ep({ ticker: "COO", security_id: "s6", matured: false })]),
  ],
};

function setup() {
  h.hook.mockReturnValue({ data, isLoading: false, error: null });
  const onSelectThesis = vi.fn();
  render(
    <MemoryRouter>
      <ResultsWall asof="2026-07-24" onSelectThesis={onSelectThesis} />
    </MemoryRouter>,
  );
  return onSelectThesis;
}

beforeEach(() => {
  h.hook.mockReset();
  h.record.mockReturnValue({ data: undefined });
});

describe("ResultsWall", () => {
  it("draws one tile per finished arm, grouped, with the return and its sign tone", () => {
    setup();
    expect(screen.getAllByTestId("rw-group")).toHaveLength(1);
    const tiles = screen.getAllByTestId("rw-tile");
    expect(tiles.map((t) => within(t).getByText(/^[A-Z]{3}$/).textContent)).toEqual(["UPP", "DWN", "NOB", "CEN"]);
    expect(within(tiles[0]).getByText("+12.0%")).toHaveClass("pos");
    expect(within(tiles[1]).getByText("-80.0%")).toHaveClass("neg");
  });

  it("marks a clipped tile, and counts it", () => {
    setup();
    expect(within(screen.getAllByTestId("rw-tile")[1]).getByTestId("rw-clip")).toHaveTextContent("clipped below");
    expect(screen.getByText(/1 tile clipped/)).toBeInTheDocument();
  });

  it("keeps a not-scored tile, grayed and counted, and says why in words", () => {
    setup();
    const cen = screen.getAllByTestId("rw-tile")[3];
    expect(cen).toHaveClass("rw-unscored");
    expect(within(cen).getByText("not scored: censored start")).toBeInTheDocument();
    expect(screen.getAllByText(/1 not scored/).length).toBeGreaterThanOrEqual(2);
  });

  it("says so in words for a tile with no bars", () => {
    setup();
    expect(within(screen.getAllByTestId("rw-tile")[2]).getAllByText("no bars in the scored window").length).toBeGreaterThan(0);
  });

  it("counts what is not here and links Record Lanes with the as-of; no aggregates", () => {
    setup();
    const foot = screen.getByTestId("rw-foot");
    expect(foot).toHaveTextContent("1 live arm and 1 cooling arm");
    expect(within(foot).getByRole("link", { name: "Record Lanes" })).toHaveAttribute("href", "/dashboards/record-lanes?asof=2026-07-24");
    expect(document.body.textContent).not.toMatch(/hit rate|average|median|mean/i);
  });

  it("re-sorts on the chip without dropping a tile", async () => {
    setup();
    await userEvent.click(screen.getByRole("button", { name: "largest move first" }));
    const tiles = screen.getAllByTestId("rw-tile");
    expect(tiles).toHaveLength(4);
    expect(within(tiles[0]).getByText("DWN")).toBeInTheDocument();
  });

  it("opens the scorecard drawer on a click, with Company view and Open in Cockpit", async () => {
    const onSelect = setup();
    await userEvent.click(screen.getAllByTestId("rw-tile")[0]);
    expect(screen.getByTestId("scorecard")).toHaveTextContent("UPP in Alpha");
    await userEvent.click(screen.getByRole("button", { name: "Open in Cockpit ↗" }));
    expect(onSelect).toHaveBeenCalledWith("a", "UPP");
    await userEvent.click(screen.getAllByTestId("rw-tile")[0]);
    await userEvent.click(screen.getByRole("button", { name: "Company view" }));
    expect(screen.getByTestId("company-drawer")).toHaveTextContent("s1");
  });
});
