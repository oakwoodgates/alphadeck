import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { setRecordStart } from "../../__tests__/recordStart";

import RecordTimeline from "../RecordTimeline";
import type { TimelineEpisode, TimelineThesis } from "../useRecordTimeline";

vi.mock("../../../api/hooks", async (orig) =>
  (await import("../../__tests__/recordStart")).withRecordStartStub(await orig<typeof import("../../../api/hooks")>()),
);
const h = vi.hoisted(() => ({ useRecordTimeline: vi.fn() }));
vi.mock("../useRecordTimeline", () => ({ useRecordTimeline: h.useRecordTimeline }));
vi.mock("../../../scoreboard/EpisodeScorecard", () => ({
  EpisodeScorecard: ({ ep }: { ep: { ticker: string } }) => <div data-testid="scorecard">{ep.ticker} scorecard</div>,
}));
vi.mock("../../CompanyDrawer", () => ({ CompanyDrawer: () => null }));

const ASOF = "2026-12-01";
const ep = (over: Partial<TimelineEpisode>): TimelineEpisode =>
  ({
    thesis_id: "t1",
    security_id: "s1",
    ticker: "ZZA",
    company_name: "Zed Alpha Test",
    arm_date: "2026-11-01",
    dearm_date: null,
    close_reason: "window_end",
    status: "open",
    matured: false,
    censored_start: false,
    ingest_flagged: false,
    exit_by: "2026-12-20",
    arm_until: "2026-11-10",
    forward_return: 0.042,
    insufficient_prices: false,
    tape_behind_market: false,
    ...over,
  }) as TimelineEpisode;
const thesis = (id: string, name: string, episodes: TimelineEpisode[], archived = false): TimelineThesis =>
  ({ thesis_id: id, name, archived, episodes }) as unknown as TimelineThesis;

const final = (over: Partial<TimelineEpisode>) =>
  ep({ status: "closed", matured: true, dearm_date: "2026-10-05", close_reason: "conviction_aged_out", exit_by: "2026-11-15", arm_date: "2026-10-01", forward_return: -0.031, ...over });

function serve(theses: TimelineThesis[]) {
  h.useRecordTimeline.mockReturnValue({ data: { theses, edition: { number: 0 } }, isError: false });
}
const renderIt = (onSelect = vi.fn()) => render(<RecordTimeline asof={ASOF} onSelectThesis={onSelect} />);

beforeEach(() => {
  h.useRecordTimeline.mockReset();
  setRecordStart(undefined);
});

describe("Record Timeline", () => {
  it("groups under thesis headings with counts; a group with nothing live or cooling starts folded", () => {
    serve([
      thesis("t1", "Alpha Test Group", [ep({}), ep({ security_id: "s2", ticker: "ZZB", arm_date: "2026-11-05" })]),
      thesis("t2", "Beta Test Group", [final({ thesis_id: "t2", security_id: "s3", ticker: "ZZC" })]),
    ]);
    renderIt();
    const heads = document.querySelectorAll(".rtl-head");
    expect(heads[0]).toHaveTextContent("Alpha Test Group");
    expect(heads[0]).toHaveTextContent("2 episodes · 2 live");
    expect(heads[1]).toHaveTextContent("Beta Test Group");
    expect(heads[1]).toHaveTextContent("1 episode · 1 final");
    // rows by arm date, newest first; the folded group's row is hidden, its heading and count stay
    expect(screen.getAllByTestId("rtl-row").map((r) => within(r).getByText(/^ZZ/).textContent)).toEqual(["ZZB", "ZZA"]);
  });

  it("a user fold toggle beats the default, and Fold all / Unfold all win over it", async () => {
    serve([
      thesis("t1", "Alpha Test Group", [ep({})]),
      thesis("t2", "Beta Test Group", [final({ thesis_id: "t2", ticker: "ZZC", security_id: "s3" })]),
    ]);
    renderIt();
    await userEvent.click(screen.getByRole("button", { name: /Beta Test Group/ }));
    expect(screen.getAllByTestId("rtl-row")).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: "Fold all" }));
    expect(screen.queryAllByTestId("rtl-row")).toHaveLength(0);
    expect(document.querySelectorAll(".rtl-head")).toHaveLength(2);
    await userEvent.click(screen.getByRole("button", { name: "Unfold all" }));
    expect(screen.getAllByTestId("rtl-row")).toHaveLength(2);
  });

  it("draws a live bar with the accent class, a final one grayed, and a ring for a held position", () => {
    const took = { action: "took", running: true } as TimelineEpisode["operator"];
    serve([thesis("t1", "Alpha Test Group", [ep({}), final({ ticker: "ZZC", security_id: "s3", operator: took })])]);
    renderIt();
    userEvent.setup();
    const bars = screen.getAllByRole("button", { name: /armed 2026/ });
    expect(bars.find((b) => b.getAttribute("data-phase") === "live")).toHaveClass("rtl-live");
    const fin = bars.find((b) => b.getAttribute("data-phase") === "final");
    expect(fin).toHaveClass("rtl-final", "rtl-hold");
  });

  it("marks a censored start with an open edge and says so in the name column", () => {
    serve([thesis("t1", "Alpha Test Group", [ep({ censored_start: true })])]);
    renderIt();
    expect(screen.getByRole("button", { name: /ZZA, live/ })).toHaveAttribute("data-open-left", "censored");
    expect(document.querySelector(".rtl-sub")).toHaveTextContent("start unknown");
  });

  it("hover shows dates, the labeled return and the close reason in plain English", async () => {
    serve([thesis("t1", "Alpha Test Group", [ep({ status: "closed", dearm_date: "2026-11-12", close_reason: "arm_until_lapsed" })])]);
    renderIt();
    await userEvent.hover(screen.getByRole("button", { name: /ZZA, cooling/ }));
    const detail = screen.getByTestId("rtl-detail");
    expect(detail).toHaveTextContent("running: +4.2%");
    expect(detail).toHaveTextContent("entry window lapsed");
    expect(detail).toHaveTextContent("scored window to Dec 20, 2026");
    expect(detail).toHaveTextContent("phase: cooling");
  });

  it("shows the range chips only when they change the page, and counts what a range hides", async () => {
    const old = final({ arm_date: "2025-02-01", dearm_date: "2025-02-05", exit_by: "2025-03-10", security_id: "s9", ticker: "ZZO" });
    serve([thesis("t1", "Alpha Test Group", [ep({}), old])]);
    renderIt();
    expect(screen.getByTestId("rtl-hidden")).toHaveTextContent("1 older episode outside this range");
    await userEvent.click(screen.getByRole("button", { name: "All" }));
    expect(screen.queryByTestId("rtl-hidden")).toBeNull();
    expect(screen.getAllByTestId("rtl-row")).toHaveLength(2);
  });

  it("presses the chip showing the same set when the default range is not among the chips", () => {
    const mid = final({ arm_date: "2026-06-10", dearm_date: "2026-06-12", exit_by: "2026-07-10", security_id: "s2", ticker: "ZZM" });
    const old = final({ arm_date: "2025-02-01", dearm_date: "2025-02-05", exit_by: "2025-03-10", security_id: "s9", ticker: "ZZO" });
    serve([thesis("t1", "Alpha Test Group", [ep({}), mid, old])]);
    renderIt();
    const pressed = screen.getAllByRole("button", { pressed: true }).map((b) => b.textContent);
    expect(pressed).toEqual(["12 mo"]);
    expect(screen.queryByRole("button", { name: "6 mo" })).toBeNull();
  });

  it("shows no return for a single-bar open episode", async () => {
    serve([thesis("t1", "Alpha Test Group", [ep({ exit_date: "2026-11-01", forward_return: 0 })])]);
    renderIt();
    expect(document.querySelector(".rtl-sub")?.textContent).not.toMatch(/%/);
    await userEvent.hover(screen.getByRole("button", { name: /ZZA, live/ }));
    expect(screen.getByTestId("rtl-detail")).not.toHaveTextContent("0.0%");
  });

  it("draws no range control when every range shows the same episodes", () => {
    serve([thesis("t1", "Alpha Test Group", [ep({})])]);
    renderIt();
    expect(screen.queryByRole("group", { name: "Range" })).toBeNull();
  });

  it("marks an archived group quietly", () => {
    serve([thesis("t1", "Alpha Test Group", [ep({})], true)]);
    renderIt();
    expect(screen.getByText("archived")).toBeInTheDocument();
  });

  it("opens the Scoreboard drawer on a click, and Open in Cockpit hands the thesis on", async () => {
    const onSelect = vi.fn();
    serve([thesis("t1", "Alpha Test Group", [ep({})])]);
    renderIt(onSelect);
    await userEvent.click(screen.getByRole("button", { name: /ZZA, live/ }));
    expect(screen.getByTestId("scorecard")).toHaveTextContent("ZZA scorecard");
    await userEvent.click(screen.getByRole("button", { name: /Open in Cockpit/ }));
    expect(onSelect).toHaveBeenCalledWith("t1", "ZZA");
  });

  it("scrolls the axis so the as-of line is in view on load", () => {
    const spy = vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(600);
    serve([thesis("t1", "Alpha Test Group", [ep({})])]);
    renderIt();
    const scroller = document.querySelector(".rtl-scroll") as HTMLElement;
    expect(scroller.scrollLeft).toBeGreaterThan(0);
    spy.mockRestore();
  });

  it("says the record starts later when there are no episodes", () => {
    setRecordStart("2026-12-03");
    serve([]);
    renderIt();
    expect(screen.getByTestId("record-start-note")).toHaveTextContent("The record starts on Dec 3, 2026");
  });
});
