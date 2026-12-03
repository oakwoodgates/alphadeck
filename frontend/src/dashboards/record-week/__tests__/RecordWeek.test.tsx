import { fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { setRecordStart } from "../../__tests__/recordStart";

import RecordWeek from "../RecordWeek";
import { ASOF, ep, payload, span, thesis } from "./fixtures";

vi.mock("../../../api/hooks", async (orig) =>
  (await import("../../__tests__/recordStart")).withRecordStartStub(await orig<typeof import("../../../api/hooks")>()));

const h = vi.hoisted(() => ({ useRecordWeek: vi.fn() }));
vi.mock("../useRecordWeek", () => ({ useRecordWeek: h.useRecordWeek }));
vi.mock("../../../scoreboard/EpisodeScorecard", () => ({
  EpisodeScorecard: ({ ep }: { ep: { ticker: string } }) => <div data-testid="scorecard">{ep.ticker} card</div>,
}));
vi.mock("../../CompanyDrawer", () => ({
  CompanyDrawer: ({ selection }: { selection: { nameKey: string } }) => <div data-testid="company">{selection.nameKey}</div>,
}));

function setup(data = payload([])) {
  h.useRecordWeek.mockReturnValue({ data, error: null });
  const onSelectThesis = vi.fn();
  render(<RecordWeek asof={ASOF} onSelectThesis={onSelectThesis} />);
  return { onSelectThesis };
}

const FULL = payload([
  thesis({
    episodes: [
      ep({ arm_date: "2026-12-01" }),
      ep({ ticker: "BBB", security_id: "s-bbb", arm_date: "2026-09-01", arm_until: "2026-12-05" }),
      ep({ ticker: "CCC", security_id: "s-ccc", arm_date: "2026-09-01", status: "closed", matured: true, exit_by: "2026-12-01" }),
    ],
    operator_spans: [span()],
  }),
]);

beforeEach(() => h.useRecordWeek.mockReset());

describe("This Week on the Record", () => {
  it("a quiet week shows all six headers, each with one quiet line", () => {
    setup();
    for (const k of ["armed", "dearmed", "finished", "decisions", "closing", "ends"]) {
      const sec = screen.getByTestId(`rkw-sec-${k}`);
      expect(within(sec).getByText("0")).toBeInTheDocument();
      expect(sec.querySelectorAll(".rkw-quiet")).toHaveLength(1);
    }
    expect(screen.getByText(/Calendar days, not market sessions/)).toBeInTheDocument();
  });

  it("rows carry ticker, thesis, date, words and a labeled return; the accent is only on entry windows closing", () => {
    setup(FULL);
    const armed = within(screen.getByTestId("rkw-sec-armed")).getAllByTestId("rkw-row")[0];
    expect(armed).toHaveTextContent("AAA");
    expect(armed).toHaveTextContent("Test Card");
    expect(armed).toHaveTextContent("Dec 1");
    expect(armed).toHaveTextContent("+5.0%");
    expect(armed).toHaveTextContent("running");
    const fin = within(screen.getByTestId("rkw-sec-finished")).getByTestId("rkw-row");
    expect(fin).toHaveTextContent("realized");
    const accented = document.querySelectorAll(".rkw-accent");
    expect(accented).toHaveLength(1);
    expect(screen.getByTestId("rkw-sec-closing").querySelector(".rkw-accent")).not.toBeNull();
  });

  it("the window control changes what is shown", () => {
    setup(payload([thesis({ episodes: [ep({ arm_date: "2026-11-10" })] })]));
    expect(within(screen.getByTestId("rkw-sec-armed")).queryAllByTestId("rkw-row")).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "30 days" }));
    expect(within(screen.getByTestId("rkw-sec-armed")).getAllByTestId("rkw-row")).toHaveLength(1);
  });

  it("a row opens the scorecard drawer; Open in Cockpit and Company view act on it", () => {
    const { onSelectThesis } = setup(FULL);
    fireEvent.click(within(screen.getByTestId("rkw-sec-armed")).getAllByTestId("rkw-row")[0]);
    expect(screen.getByTestId("scorecard")).toHaveTextContent("AAA card");
    fireEvent.click(screen.getByRole("button", { name: /Open in Cockpit/ }));
    expect(onSelectThesis).toHaveBeenCalledWith("t-one", "AAA");

    fireEvent.click(within(screen.getByTestId("rkw-sec-armed")).getAllByTestId("rkw-row")[0]);
    fireEvent.click(screen.getByRole("button", { name: "Company view" }));
    expect(screen.getByTestId("company")).toHaveTextContent("s-aaa");
  });

  it("an off-record span row opens the Cockpit card directly", () => {
    const { onSelectThesis } = setup(FULL);
    fireEvent.click(within(screen.getByTestId("rkw-sec-decisions")).getByTestId("rkw-row"));
    expect(onSelectThesis).toHaveBeenCalledWith("t-one", "s-zzz");
    expect(screen.queryByTestId("scorecard")).toBeNull();
  });

  it("shows the record-start note on an empty record", () => {
    setRecordStart("2026-11-01");
    setup();
    expect(screen.getByTestId("record-start-note")).toBeInTheDocument();
  });
});
