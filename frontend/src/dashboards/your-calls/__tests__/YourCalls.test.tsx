import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import YourCalls from "../YourCalls";
import { ASOF, ep, fullRecord, operator, response, thesis } from "./fixtures";

vi.mock("../../../api/hooks", async (orig) =>
  (await import("../../__tests__/recordStart")).withRecordStartStub(await orig<typeof import("../../../api/hooks")>()),
);

const h = vi.hoisted(() => ({ useYourCalls: vi.fn() }));
vi.mock("../useYourCalls", () => ({ useYourCalls: h.useYourCalls }));
vi.mock("../../../scoreboard/EpisodeScorecard", () => ({
  EpisodeScorecard: ({ ep }: { ep: { ticker?: string } }) => <div data-testid="scorecard">{ep.ticker}</div>,
}));

vi.mock("../../CompanyDrawer", () => ({
  CompanyDrawer: ({
    selection,
    onOpenCockpit,
  }: {
    selection: { thesisId: string; nameKey: string };
    onOpenCockpit: (t: string, n?: string | null) => void;
  }) => (
    <div data-testid="company-drawer" onClick={() => onOpenCockpit(selection.thesisId, selection.nameKey)}>
      {selection.thesisId}/{selection.nameKey}
    </div>
  ),
}));

function setup(data = fullRecord(), extra: Record<string, unknown> = {}) {
  h.useYourCalls.mockReturnValue({ data, isLoading: false, error: null, ...extra });
  const onSelectThesis = vi.fn();
  render(<YourCalls asof={ASOF} onSelectThesis={onSelectThesis} />);
  return { onSelectThesis };
}
const sec = (id: string) => screen.getByTestId(`yc-section-${id}`);
const tickers = (id: string) => within(sec(id)).queryAllByTestId("yc-row").map((r) => r.querySelector(".yc-tk")!.textContent);

beforeEach(() => h.useYourCalls.mockReset());

describe("YourCalls", () => {
  it("shows the four sections with counts, Needs an answer by soonest window", () => {
    setup();
    expect(sec("needs")).toHaveTextContent("Needs an answer2");
    expect(tickers("needs")).toEqual(["SOON", "LATE"]);
    expect(tickers("holding")).toEqual(["HOLD", "SPAN"]);
    expect(sec("passed")).toHaveTextContent("Passed1");
    expect(sec("closed")).toHaveTextContent("Closed out1");
  });

  it("folds Passed and Closed out, keeping their counts visible, and reopens them", async () => {
    setup();
    expect(tickers("passed")).toEqual([]);
    expect(sec("passed")).toHaveTextContent("Passed1");
    expect(sec("closed")).toHaveTextContent("Closed out1");
    const fold = within(sec("passed")).getByRole("button", { name: /Passed/ });
    await userEvent.click(fold);
    expect(tickers("passed")).toEqual(["PASS"]);
    await userEvent.click(fold);
    expect(tickers("passed")).toEqual([]);
    expect(sec("passed")).toHaveTextContent("1");
  });

  it("keeps the voided count, the closed-undecided count and the anomaly as quiet lines", () => {
    setup();
    expect(screen.getByText(/3 voided decisions left out/)).toBeInTheDocument();
    expect(screen.getByText(/1 closed arm with no decision logged is not a row here/)).toBeInTheDocument();
    expect(screen.getByTestId("yc-anomaly")).toHaveTextContent("Other Thesis: two takes overlap");
  });

  it("marks inferred fills, overrides and the take stance", async () => {
    setup();
    await userEvent.click(within(sec("closed")).getByRole("button", { name: /Closed out/ }));
    const done = within(sec("closed")).getByTestId("yc-row");
    expect(done).toHaveTextContent("+10.0% inferred");
    expect(done).toHaveTextContent("after de-arm");
    const held = within(sec("holding")).getAllByTestId("yc-row");
    expect(held[0]).toHaveTextContent("while armed");
    expect(held[0]).toHaveTextContent("held reason");
    expect(held[1]).toHaveTextContent("platform said Warming");
    expect(held[1]).toHaveTextContent("override");
    expect(held[1]).toHaveTextContent("span reason");
  });

  it("prints no difference, hit rate or average", () => {
    setup();
    expect(document.body.textContent).not.toMatch(/hit rate|average|avg|\bdelta\b|vs record|beat|missed|wrong|good call/i);
  });

  it("opens the Scoreboard drawer for an arm and jumps to the Cockpit from it", async () => {
    const { onSelectThesis } = setup();
    await userEvent.click(within(sec("needs")).getAllByTestId("yc-row")[0]);
    expect(screen.getByTestId("scorecard")).toHaveTextContent("SOON");
    await userEvent.click(screen.getByRole("button", { name: /Open in Cockpit/ }));
    expect(onSelectThesis).toHaveBeenCalledWith("t1", "SOON");
  });

  it("Company view opens the company drawer for an arm, and its Cockpit action navigates", async () => {
    const { onSelectThesis } = setup();
    await userEvent.click(within(sec("needs")).getAllByTestId("yc-row")[0]);
    await userEvent.click(screen.getByRole("button", { name: "Company view" }));
    expect(screen.queryByTestId("scorecard")).toBeNull();
    expect(screen.getByTestId("company-drawer")).toHaveTextContent("t1/n2");
    await userEvent.click(screen.getByTestId("company-drawer"));
    expect(onSelectThesis).toHaveBeenCalledWith("t1", "n2");
    expect(screen.queryByTestId("company-drawer")).toBeNull();
  });

  it("an off-record span row goes straight to the Cockpit", async () => {
    const { onSelectThesis } = setup();
    await userEvent.click(within(sec("holding")).getAllByTestId("yc-row")[1]);
    expect(screen.queryByTestId("scorecard")).toBeNull();
    expect(onSelectThesis).toHaveBeenCalledWith("t1", "SPAN");
  });

  it("an empty record says so and keeps every section with None", () => {
    setup(response([thesis()]));
    expect(screen.getAllByText("None.")).toHaveLength(4);
  });

  it("loading and error states", () => {
    h.useYourCalls.mockReturnValue({ data: undefined, isLoading: true, error: null });
    const { unmount } = render(<YourCalls asof={ASOF} onSelectThesis={vi.fn()} />);
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    unmount();
    h.useYourCalls.mockReturnValue({ data: undefined, isLoading: false, error: new Error("x") });
    render(<YourCalls asof={ASOF} onSelectThesis={vi.fn()} />);
    expect(screen.getByText("Could not load the record.")).toBeInTheDocument();
  });

  it("one open arm without a window date still shows, last", () => {
    setup(response([thesis({ episodes: [ep({ arm_until: null }), ep({ security_id: "z", ticker: "ZED", operator: operator() })] })]));
    expect(sec("needs")).toHaveTextContent("Needs an answer1");
  });
});
