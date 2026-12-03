import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { setRecordStart } from "../../__tests__/recordStart";
import RecordLanes from "../RecordLanes";
import { ASOF, ep, sample, thesis } from "./fixtures";

const h = vi.hoisted(() => ({ hook: vi.fn() }));
vi.mock("../useRecordLanes", () => ({ useRecordLanes: h.hook }));
vi.mock("../../../api/hooks", async (orig) =>
  (await import("../../__tests__/recordStart")).withRecordStartStub(await orig<typeof import("../../../api/hooks")>()),
);
// the Scoreboard's own drawer body and the shared company drawer have their own tests; stub them here
vi.mock("../../../scoreboard/EpisodeScorecard", () => ({
  EpisodeScorecard: ({ ep }: { ep: { ticker?: string } }) => <div data-testid="scorecard">{ep.ticker}</div>,
}));
vi.mock("../../CompanyDrawer", () => ({
  CompanyDrawer: ({ selection }: { selection: { nameKey: string } }) => <div data-testid="company">{selection.nameKey}</div>,
}));

function setup(theses = sample()) {
  h.hook.mockReturnValue({ data: { theses, edition: { number: 0 } }, isLoading: false, error: null });
  const onSelectThesis = vi.fn();
  render(
    <MemoryRouter>
      <RecordLanes asof={ASOF} onSelectThesis={onSelectThesis} />
    </MemoryRouter>,
  );
  return { onSelectThesis };
}

const rowTickers = (scope: HTMLElement) => within(scope).queryAllByTestId("rl-row").map((r) => r.querySelector(".rl-ticker")?.textContent);
const lane = (name: string) => screen.getByRole("region", { name });

beforeEach(() => h.hook.mockReset());

describe("Record Lanes", () => {
  it("shows Now and Cooling open, in order, with their counts", () => {
    setup();
    expect(rowTickers(lane("Now"))).toEqual(["SOON", "LATE", "OVER", "HELD"]);
    expect(screen.getByTestId("rl-count-now")).toHaveTextContent("4");
    expect(rowTickers(lane("Cooling"))).toEqual(["COOL"]);
    expect(screen.getByTestId("rl-count-cooling")).toHaveTextContent("1");
  });

  it("folds Final and Not scored closed, with counts visible, and one click opens each", async () => {
    setup();
    expect(rowTickers(lane("Final"))).toEqual([]);
    expect(rowTickers(lane("Not scored"))).toEqual([]);
    expect(within(lane("Final")).getByRole("button", { name: /Final 2/ })).toHaveAttribute("aria-expanded", "false");
    expect(within(lane("Not scored")).getByRole("button", { name: /Not scored 2/ })).toBeInTheDocument();

    await userEvent.click(within(lane("Final")).getByRole("button", { name: /Final/ }));
    expect(rowTickers(lane("Final"))).toEqual(["DONE", "BETA"]);
    expect(within(lane("Final")).getAllByText("Alpha Set").length).toBeGreaterThan(0);
    expect(within(lane("Final")).getAllByText("Beta Set").length).toBeGreaterThan(0);
    for (const r of within(lane("Final")).getAllByTestId("rl-row")) expect(r).toHaveClass("rl-muted");

    await userEvent.click(within(lane("Not scored")).getByRole("button", { name: /Not scored/ }));
    expect(rowTickers(lane("Not scored"))).toEqual(["INGE", "CENS"]);
    expect(within(lane("Not scored")).getAllByTestId("rl-row")[0]).toHaveClass("rl-muted");
    // hiding again keeps the count
    await userEvent.click(within(lane("Not scored")).getByRole("button", { name: /Not scored/ }));
    expect(rowTickers(lane("Not scored"))).toEqual([]);
    expect(within(lane("Not scored")).getByRole("button", { name: /Not scored 2/ })).toBeInTheDocument();
  });

  it("links the Now heading to the Hot Board with the as-of", () => {
    setup();
    const link = within(lane("Now")).getByRole("link", { name: "Now" });
    expect(link.getAttribute("href")).toBe(`/dashboards/hot-board?asof=${ASOF}`);
  });

  it("puts the one accent on a live arm only", () => {
    setup();
    const now = within(lane("Now")).getAllByTestId("rl-row");
    expect(now[0].querySelector(".rl-phase")).toHaveClass("rl-live");
    expect(now[3].querySelector(".rl-phase")).not.toHaveClass("rl-live"); // held, not armed
    expect(within(lane("Cooling")).getAllByTestId("rl-row")[0].querySelector(".rl-live")).toBeNull();
  });

  it("states the phase word and clock, and the return as running or realized", async () => {
    setup();
    const first = within(lane("Now")).getAllByTestId("rl-row")[0];
    expect(first).toHaveTextContent("armed entry window 2 days left");
    expect(first).toHaveTextContent("running");
    await userEvent.click(within(lane("Final")).getByRole("button", { name: /Final/ }));
    expect(within(lane("Final")).getAllByTestId("rl-row")[0]).toHaveTextContent("realized");
  });

  it("keeps only the exception badges, and an archived mark on the thesis", async () => {
    setup();
    expect(screen.queryByText("OPEN")).toBeNull();
    expect(screen.queryByText("MATURED")).toBeNull();
    expect(screen.queryByText("WINDOW LAPSED")).toBeNull();
    await userEvent.click(within(lane("Not scored")).getByRole("button", { name: /Not scored/ }));
    expect(screen.getByText("CENSORED")).toBeInTheDocument();
    expect(screen.getByText("INGEST")).toBeInTheDocument();
    expect(within(lane("Not scored")).getAllByText("archived").length).toBe(1);
  });

  it("draws a track on every row", () => {
    setup();
    expect(screen.getAllByTestId("rl-track").length).toBe(screen.getAllByTestId("rl-row").length);
  });

  it("opens the scorecard on a row click, with Company view and Cockpit actions", async () => {
    const { onSelectThesis } = setup();
    await userEvent.click(within(lane("Now")).getAllByTestId("rl-row")[0]);
    expect(screen.getByTestId("scorecard")).toHaveTextContent("SOON");
    await userEvent.click(screen.getByRole("button", { name: "Company view" }));
    expect(screen.getByTestId("company")).toHaveTextContent("s2");

    await userEvent.click(within(lane("Cooling")).getAllByTestId("rl-row")[0]);
    await userEvent.click(screen.getByRole("button", { name: /Open in Cockpit/ }));
    expect(onSelectThesis).toHaveBeenCalledWith("t-alpha", "COOL");
  });

  it("shows a dash, not +0.0%, for an open episode whose only bar is the arm day", () => {
    setup([thesis("t-alpha", "Alpha Set", [ep({ ticker: "FRSH", security_id: "f1", arm_date: ASOF, exit_date: ASOF, forward_return: 0 } as never)])]);
    const row = within(lane("Now")).getByTestId("rl-row");
    expect(row.querySelector(".rl-ret .rl-num")).toHaveTextContent("—");
    expect(row).not.toHaveTextContent("0.0%");
    expect(row).toHaveTextContent("awaiting forward bar");
  });

  it("says so when nothing is armed, and renders the record-start note on an empty record", () => {
    setRecordStart("2026-12-03");
    setup([]);
    expect(screen.getByText("Nothing armed or held at this as-of.")).toBeInTheDocument();
    expect(screen.getByTestId("record-start-note")).toBeInTheDocument();
    expect(screen.getByTestId("rl-count-now")).toHaveTextContent("0");
  });
});
