import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";

import type { AdminTapeCrosscheckOut, AdminTapeCrosscheckRowOut } from "../../api/hooks";
import { TapeCrossCheck, findingWords, sortedRows } from "../TapeCrossCheck";

afterEach(cleanup);

const row = (ticker: string | null, kind: string, extra: Partial<AdminTapeCrosscheckRowOut> = {}) =>
  ({ security_id: `id-${ticker ?? "none"}`, ticker, kind, split_shaped: false, otc: false, ...extra }) as AdminTapeCrosscheckRowOut;

const LINE = "Massive.com cross-check · Oct 23: 679 agree with Yahoo's close, 0 disagree";
const cc = (extra: Partial<AdminTapeCrosscheckOut> = {}) =>
  ({
    session: "2026-10-23",
    status: "on",
    judged: 680,
    compared: 679,
    agree: 679,
    by_quote: 0,
    one_source: 0,
    no_close: 0,
    massive_unreadable: 0,
    quote_unreadable: 0,
    disagree: 0,
    vendor_gap: 0,
    no_trade: 0,
    unmapped: 0,
    line: LINE,
    stale_lines: [],
    rows: [],
    ...extra,
  }) as AdminTapeCrosscheckOut;

const FOUND = cc({
  disagree: 2,
  vendor_gap: 1,
  no_trade: 1,
  stale_lines: ["STOP: no close stored since 2026-10-01, but Massive.com shows it traded tonight (12.5)"],
  rows: [
    row("ZED", "disagree", { ours: 10.5, massive: 10, ratio: 1.05 }),
    row("HALF", "disagree", { ours: 5, massive: 10, ratio: 0.5, split_shaped: true, split: "2-for-1 of 2026-10-23" }),
    row(null, "vendor_gap", { massive: 0.0000001, otc: true }),
    row("HALT", "no_trade", { ours: 3 }),
  ],
});

const companies = () => screen.getAllByTestId("adm-xc-row").map((r) => r.querySelector("td")?.textContent);

describe("TapeCrossCheck", () => {
  it("renders nothing without a block", () => {
    const { container } = render(<TapeCrossCheck cc={null} />);
    expect(container.innerHTML).toBe("");
  });

  it("is the backend's one quiet line on a clean night", () => {
    render(<TapeCrossCheck cc={cc()} />);
    const el = screen.getByTestId("adm-crosscheck");
    expect(el.textContent).toBe(LINE);
    expect(el.className).toContain("adm-quiet");
    expect(screen.queryByTestId("adm-xc-table")).toBeNull();
  });

  it("stays quiet, with its list, when the only rows could not be compared", () => {
    render(<TapeCrossCheck cc={cc({ no_trade: 1, rows: [row("HALT", "no_trade", { ours: 3 })] })} />);
    const summary = screen.getByTestId("adm-crosscheck").querySelector("summary");
    expect(summary?.className).toContain("adm-quiet");
    expect(summary?.textContent).toBe(LINE);
    expect(companies()).toEqual(["HALT"]);
  });

  it("keeps the count per class in one quiet line above the findings", () => {
    render(<TapeCrossCheck cc={FOUND} />);
    const line = screen.getByTestId("adm-xc-line");
    expect(line.textContent).toBe(LINE);
    expect(line.className).toContain("adm-quiet");
  });

  it("says when a price is Yahoo's last of the day, not a close", () => {
    const rows = [row("LAST", "disagree", { ours: 11, massive: 10, by_quote: true }), row("SENT", "disagree", { ours: 12, massive: 10 })];
    render(<TapeCrossCheck cc={cc({ disagree: 2, rows })} />);
    const [last, sent] = screen.getAllByTestId("adm-xc-row");
    expect(last.textContent).toContain("Yahoo sent no close: its last price that day");
    expect(sent.textContent).not.toContain("sent no close");
  });

  it("names Massive.com's first close when a later read of that night's file changed it", () => {
    const rows = [row("REREAD", "disagree", { ours: 12, massive: 11, first_massive: 10 }), row("SAME", "disagree", { ours: 12, massive: 10 })];
    render(<TapeCrossCheck cc={cc({ disagree: 2, rows })} />);
    const [reread, same] = screen.getAllByTestId("adm-xc-row");
    expect(reread.textContent).toContain("Massive.com first said");
    expect(same.textContent).not.toContain("first said");
  });

  it("puts the counts first when it found something, never loud", () => {
    render(<TapeCrossCheck cc={FOUND} />);
    const el = screen.getByTestId("adm-crosscheck");
    const summary = el.querySelector("summary");
    expect(summary?.textContent).toBe(
      "Closing prices · 2 Yahoo prices disagree with Massive.com · 1 company traded with no stored close · " +
        "1 stopped price tape still trading for 2026-10-23",
    );
    expect(summary?.className).not.toContain("adm-quiet");
    expect(el.querySelector(".adm-loud")).toBeNull();
    expect(screen.getByTestId("adm-xc-stale").textContent).toContain("STOP: no close stored since");
  });

  it("names every row: by id with no ticker, both closes, the ratio and the split", () => {
    render(<TapeCrossCheck cc={FOUND} />);
    expect(companies()).toEqual(["HALF", "ZED", "id-none", "HALT"]);
    const [half, , noTicker] = screen.getAllByTestId("adm-xc-row");
    expect(half.textContent).toContain("x0.5");
    expect(half.textContent).toContain("near the size of a listed split: 2-for-1 of 2026-10-23");
    expect(within(noTicker).getByText("0.0000001")).toBeTruthy();
    expect(noTicker.textContent).toContain("OTC");
  });

  it("filters by finding and sorts by a column, both ways", () => {
    render(<TapeCrossCheck cc={FOUND} />);
    fireEvent.change(screen.getByTestId("adm-xc-kind"), { target: { value: "disagree" } });
    expect(companies()).toEqual(["HALF", "ZED"]);
    fireEvent.click(screen.getByTestId("adm-xc-sort-ours"));
    expect(companies()).toEqual(["ZED", "HALF"]);
    fireEvent.click(screen.getByTestId("adm-xc-sort-ours"));
    expect(companies()).toEqual(["HALF", "ZED"]);
    fireEvent.change(screen.getByTestId("adm-xc-kind"), { target: { value: "" } });
    expect(companies()).toHaveLength(4);
  });

  it("lists an earlier night's finding with the night it was found, beside tonight's", () => {
    const rows = [
      row("ZED", "disagree", { ours: 10.5, massive: 10, ratio: 1.05, session: "2026-10-23" }),
      row("ZED", "disagree", { ours: 11, massive: 10, ratio: 1.1, session: "2026-10-20", earlier: true }),
      row("GAP", "vendor_gap", { massive: 4, session: "2026-10-21", earlier: true }),
    ];
    render(<TapeCrossCheck cc={cc({ disagree: 1, earlier: 2, rows })} />);
    expect(screen.getByTestId("adm-crosscheck").querySelector("summary")?.textContent).toBe(
      "Closing prices · 1 Yahoo price disagrees with Massive.com for 2026-10-23 · 2 findings from earlier nights still open",
    );
    fireEvent.click(screen.getByTestId("adm-xc-sort-session"));
    const nights = () => screen.getAllByTestId("adm-xc-row").map((r) => r.querySelectorAll("td")[2]?.textContent);
    expect(nights()).toEqual(["2026-10-20", "2026-10-21", "2026-10-23"]);
    fireEvent.change(screen.getByTestId("adm-xc-kind"), { target: { value: "vendor_gap" } });
    expect(companies()).toEqual(["GAP"]);
  });

  it("keeps the earlier findings and still says so when tonight's check or the re-check failed", () => {
    const rows = [row("GAP", "vendor_gap", { massive: 4, session: "2026-10-21", earlier: true })];
    const { rerender } = render(<TapeCrossCheck cc={cc({ error: "db down", line: "not checked", earlier: 1, rows })} />);
    expect(screen.getByTestId("adm-xc-line").className).toContain("adm-loud");
    expect(companies()).toEqual(["GAP"]);
    rerender(<TapeCrossCheck cc={cc({ earlier: 1, earlier_error: "db down", rows })} />);
    expect(screen.getByTestId("adm-xc-line").className).toContain("adm-quiet");
    expect(screen.getByTestId("adm-xc-earlier-error").className).toContain("adm-loud");
    expect(companies()).toEqual(["GAP"]);
  });

  it("pages a long list", () => {
    const many = Array.from({ length: 30 }, (_, i) => row(`T${String(i).padStart(2, "0")}`, "no_trade", { ours: i }));
    render(<TapeCrossCheck cc={cc({ no_trade: 30, rows: many })} />);
    expect(companies()).toHaveLength(25);
    fireEvent.click(screen.getByLabelText("Next page"));
    expect(companies()).toEqual(["T25", "T26", "T27", "T28", "T29"]);
  });

  it("says so when the check failed, and is quiet when it is off", () => {
    const { rerender } = render(<TapeCrossCheck cc={cc({ error: "db down", line: "not checked — db down" })} />);
    expect(screen.getByTestId("adm-crosscheck").className).toContain("adm-loud");
    rerender(<TapeCrossCheck cc={cc({ status: "failed", line: "the Massive.com read failed" })} />);
    expect(screen.getByTestId("adm-crosscheck").className).toBe("adm-line");
    rerender(<TapeCrossCheck cc={cc({ status: "off", line: "off (no MASSIVE_API_KEY)" })} />);
    expect(screen.getByTestId("adm-crosscheck").className).toContain("adm-quiet");
  });
});

describe("the words and the order", () => {
  it("has no finding for rows that could not be compared", () => {
    expect(findingWords(cc({ no_trade: 3, unmapped: 2 }))).toBeNull();
    expect(findingWords(cc({ disagree: 1 }))).toBe("1 Yahoo price disagrees with Massive.com");
  });

  it("ranks a ratio by its distance either way and puts a missing one last", () => {
    const rows = [row("NONE", "vendor_gap"), row("NEAR", "disagree", { ratio: 1.05 }), row("HALF", "disagree", { ratio: 0.5 })];
    expect(sortedRows(rows, "ratio", "desc").map((r) => r.ticker)).toEqual(["HALF", "NEAR", "NONE"]);
    expect(sortedRows(rows, "ratio", "asc").map((r) => r.ticker)).toEqual(["NEAR", "HALF", "NONE"]);
  });
});

describe("what could not be read", () => {
  it.each([
    ["on a clean night", []],
    ["beside a list", FOUND.rows],
  ])("counts the lost rows and the lost earlier findings %s", (_when, rows) => {
    render(<TapeCrossCheck cc={cc({ unreadable: 2, carried_unreadable: 1, rows })} />);
    expect(screen.getByTestId("adm-xc-unreadable")).toHaveTextContent("2 rows could not be read");
    expect(screen.getByTestId("adm-xc-carried-unreadable")).toHaveTextContent("1 finding from earlier nights could not be read");
  });
});
