import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminFailingFetchesOut, AdminFailingFetchOut } from "../../api/hooks";
import { FailingFetches, unreadWords } from "../FailingFetches";

// The Failing fetches card over a mocked read, typed against the generated wire shapes. The gates: absent only when
// everything was read and nothing fails; an unread record or row is said, never "all clear"; plain, never loud, but
// for a newest record that could not be read. Made-up names only.

const h = vi.hoisted(() => ({ q: {} as Record<string, unknown> }));
vi.mock("../../api/hooks", () => ({ useAdminFailingFetches: () => h.q }));

const row = (over: Partial<AdminFailingFetchOut> = {}): AdminFailingFetchOut => ({
  security_id: "00000000-0000-0000-0000-000000000001",
  ticker: "AAA",
  cik: "0000000101",
  leg: "form4",
  fetch: "insider filings",
  passes: 3,
  at_least: false,
  since: "2099-01-05",
  last_failed: "2099-01-07",
  reason: "404 Not Found",
  ...over,
});
const readout = (over: Partial<AdminFailingFetchesOut> = {}): AdminFailingFetchesOut => ({
  asof: "2099-01-07",
  passes_read: 20,
  records_read: 20,
  unreadable_runs: 0,
  newer_unreadable: 0,
  unreadable_rows: 0,
  rows: [],
  ...over,
});
const show = (data: AdminFailingFetchesOut | undefined, more: Record<string, unknown> = {}) => {
  h.q = { data, isError: false, error: null, ...more };
  return render(
    <MemoryRouter>
      <FailingFetches />
    </MemoryRouter>,
  );
};
const names = () => screen.getAllByTestId("adm-ff-row").map((r) => within(r).getAllByRole("link")[0].textContent);

const TWO = [
  row(),
  row({
    security_id: "00000000-0000-0000-0000-000000000002",
    ticker: "BBB",
    cik: null,
    leg: "price",
    fetch: "prices",
    passes: 20,
    at_least: true,
    since: "2098-12-10",
  }),
];

describe("FailingFetches", () => {
  beforeEach(() => {
    h.q = {};
  });

  it("is absent when the records were read and nothing fails, and while loading", () => {
    expect(show(readout()).container).toBeEmptyDOMElement();
    expect(show(undefined).container).toBeEmptyDOMElement();
  });

  it("names the company, the fetch in plain words, the count and the reason, longest failing first", () => {
    show(readout({ rows: TWO }));
    expect(names()).toEqual(["BBB", "AAA"]);
    const [b, a] = screen.getAllByTestId("adm-ff-row");
    expect(b).toHaveTextContent("at least 20");
    expect(b).toHaveTextContent("2098-12-10 or earlier");
    expect(a).toHaveTextContent("AAA · CIK 0000000101insider filings32099-01-052099-01-07404 Not Found");
    expect(document.querySelector(".adm-loud")).toBeNull();
  });

  it("links a price row, and only a price row, to Prices & splits", () => {
    show(readout({ rows: TWO }));
    const links = screen.getAllByRole("link", { name: "open Prices & splits" });
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute("href", "/admin/prices-splits");
  });

  it("sorts by every column and filters by fetch", () => {
    show(readout({ rows: TWO }));
    for (const key of ["company", "fetch", "since", "last_failed", "reason", "passes"]) {
      fireEvent.click(screen.getByTestId(`adm-ff-sort-${key}`));
      expect(screen.getByTestId(`adm-ff-sort-${key}`).closest("th")).not.toHaveAttribute("aria-sort", "none");
    }
    fireEvent.click(screen.getByTestId("adm-ff-sort-company"));
    expect(names()).toEqual(["AAA", "BBB"]);
    fireEvent.click(screen.getByTestId("adm-ff-sort-company"));
    expect(names()).toEqual(["BBB", "AAA"]);
    fireEvent.change(screen.getByTestId("adm-ff-fetch"), { target: { value: "form4" } });
    expect(names()).toEqual(["AAA"]);
  });

  it("pages a long list", () => {
    const many = Array.from({ length: 60 }, (_, i) =>
      row({ security_id: `00000000-0000-0000-0000-0000000001${String(i).padStart(2, "0")}`, ticker: `T${i}` }),
    );
    show(readout({ rows: many }));
    expect(screen.getByTestId("adm-ff-range")).toHaveTextContent("of 60");
    expect(screen.getAllByTestId("adm-ff-row").length).toBeLessThan(60);
  });

  it("never reads as all clear when a run record or a row could not be read", () => {
    show(readout({ unreadable_runs: 2, unreadable_rows: 1 }));
    const lines = screen.getAllByTestId("adm-ff-unread").map((e) => e.textContent);
    expect(lines[0]).toMatch(/^2 run records could not be read, so a failing fetch may be missing/);
    expect(lines[1]).toMatch(/^1 row of the run records could not be read/);
    expect(screen.getByTestId("adm-ff-none")).toHaveTextContent("in the records that could be read");
  });

  it("says not known when no pass could be read, with no 'no failing fetch' line", () => {
    show(readout({ asof: null, passes_read: 0, records_read: 0, unreadable_runs: 3 }));
    expect(screen.getByTestId("adm-ff-unread")).toHaveTextContent(
      "Not known: 3 run records could not be read. A fetch may be failing.",
    );
    expect(screen.queryByTestId("adm-ff-none")).toBeNull();
    expect(unreadWords(readout({ asof: null, passes_read: 0, records_read: 4 }))).toEqual([
      "Not known: none of the 4 that could be read is a finished live pass. A fetch may be failing.",
    ]);
    // a stack that has never run has nothing to say
    expect(unreadWords(readout({ asof: null, passes_read: 0, records_read: 0 }))).toEqual([]);
  });

  it("says loudly when the newest run record is the unread one", () => {
    show(readout({ rows: TWO, unreadable_runs: 1, newer_unreadable: 1 }));
    expect(screen.getByTestId("adm-ff-run-gap")).toHaveClass("adm-loud");
  });

  it("shows a failed read", () => {
    show(undefined, { isError: true, error: new Error("boom") });
    expect(screen.getByTestId("adm-failing-fetches")).toHaveTextContent("Failing fetches unavailable");
  });
});
