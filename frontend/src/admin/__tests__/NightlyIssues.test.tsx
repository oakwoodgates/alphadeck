import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import type { AdminNightlyIssuesOut } from "../../api/hooks";
import { NightlyIssuesBlock, NoSecFactsLine } from "../NightlyIssues";

// The standing "Nightly issues" block on the Overview's Cron health card: hidden when nothing is true, one line per
// item that is, the company lists collapsed, theses a count only. Synthetic data.
const EMPTY: AdminNightlyIssuesOut = {
  asof: "2026-11-06",
  passenger_failures: [],
  failed_steps: [],
  thesis_fundamentals_errors: 0,
  thesis_fundamentals_errors_asof: null,
  fundamentals_not_evaluated_since: null,
  refresh_failed: [],
  refresh_skipped: [],
  newly_missing: [],
  cron_at_fallback: false,
  cron_at_configured: null,
  non_session: null,
  skipped_filings_new: [],
  read_error: false,
};

const FULL: AdminNightlyIssuesOut = {
  ...EMPTY,
  passenger_failures: [
    { leg: "fund_radar", raised: true, errors: 0, passes: 3, since: "2026-11-04", sample: "RuntimeError: x" },
    { leg: "shell_sweep", raised: false, errors: 2, passes: 1, since: "2026-11-06", sample: "first item" },
  ],
  failed_steps: [
    { step: "split_list", what: "The split list could not be read", detail: "HTTP 503", passes: 2, since: "2026-11-05" },
    { step: "split_calloffs", what: "The check failed", detail: null, passes: 1, since: "2026-11-06" },
  ],
  thesis_fundamentals_errors: 2,
  thesis_fundamentals_errors_asof: "2026-11-06",
  fundamentals_not_evaluated_since: "2026-11-05",
  refresh_failed: [
    {
      security_id: "s1",
      ticker: "TKA",
      cik: "0000000001",
      since: "2026-11-06",
      error: "HTTP 503",
      beyond_walk: false,
    },
  ],
  refresh_skipped: [
    {
      security_id: "s3",
      ticker: "RFSH",
      cik: "0000000003",
      since: "2026-11-06",
      error: "another writer holds it",
      beyond_walk: false,
    },
  ],
  newly_missing: [
    { security_id: "s2", ticker: null, cik: null, since: "2026-11-06", last_clean: "2026-11-05", beyond_walk: false },
  ],
  cron_at_fallback: true,
  cron_at_configured: "25:99",
  non_session: { asof: "2026-11-07", at: "2026-11-08T03:30:00Z", shape: "catch-up", run_kind: "cron" },
  late_steps_unfinished_asof: "2026-11-06",
  read_error: true,
};

describe("NightlyIssuesBlock", () => {
  it("shows nothing when the block is null or every item is empty", () => {
    const { container, rerender } = render(<NightlyIssuesBlock issues={null} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<NightlyIssuesBlock issues={undefined} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<NightlyIssuesBlock issues={EMPTY} />);
    expect(container).toBeEmptyDOMElement();
    expect(screen.queryByTestId("adm-nightly-issues")).toBeNull();
  });

  it("shows each item when it is set", () => {
    render(<NightlyIssuesBlock issues={FULL} />);
    const legs = screen.getAllByTestId("adm-ni-leg");
    expect(legs[0]).toHaveTextContent(
      "Passenger leg fund_radar failed on 3 passes running, since the 2026-11-04 pass: RuntimeError: x",
    );
    expect(legs[1]).toHaveTextContent(
      "Passenger leg shell_sweep finished with 2 item errors on the 2026-11-06 pass: first item",
    );
    expect(screen.getAllByTestId("adm-ni-step").map((x) => x.textContent)).toEqual([
      "The split list could not be read (2 passes running, since the 2026-11-05 pass): HTTP 503",
      "The check failed (the 2026-11-06 pass)",
    ]);
    expect(screen.getByTestId("adm-ni-thesis-errors")).toHaveTextContent(
      "The fundamentals refresh failed for 2 whole theses on the 2026-11-06 pass",
    );
    expect(screen.getByTestId("adm-ni-not-evaluated")).toHaveTextContent("since the 2026-11-05 pass");
    expect(screen.getByTestId("adm-ni-cron-at")).toHaveTextContent(
      'ALPHADECK_CRON_AT is "25:99", not a valid HH:MM, so the cron sidecar runs at its 22:30 fallback',
    );
    expect(screen.getByTestId("adm-ni-non-session")).toHaveTextContent(
      "A sidecar catch-up for 2026-11-07 did nothing: it is not a market session. A sidecar run on a non-session " +
        "date means the shell's calendar check fell back to Mon-Fri.",
    );
    expect(screen.getByTestId("adm-ni-refresh-failed")).toHaveTextContent(
      "Fundamentals refresh failed for 1 company",
    );
    expect(screen.getByTestId("adm-ni-refresh-failed")).toHaveTextContent(
      "TKA · CIK 0000000001 · since the 2026-11-06 pass: HTTP 503",
    );
    expect(screen.getByTestId("adm-ni-refresh-skipped")).toHaveTextContent(
      "Fundamentals refresh skipped for 1 company because another job held it; the stored fundamentals stay as " +
        "last refreshed",
    );
    expect(screen.getByTestId("adm-ni-refresh-skipped")).toHaveTextContent(
      "RFSH · CIK 0000000003 · skipped on the 2026-11-06 pass: another writer holds it",
    );
    expect(screen.getByTestId("adm-ni-late-steps")).toHaveTextContent(
      "The late steps did not finish on the newest pass (2026-11-06)",
    );
    expect(screen.getByTestId("adm-ni-read-error")).toHaveTextContent("Part of this block could not be read.");
    // a company with no ticker is listed by its id, never dropped
    expect(screen.getByTestId("adm-ni-newly-missing")).toHaveTextContent(
      "s2 · 404 since the 2026-11-06 pass, last read clean 2026-11-05",
    );
  });

  it("shows one item alone, and the others stay hidden", () => {
    render(<NightlyIssuesBlock issues={{ ...EMPTY, fundamentals_not_evaluated_since: "2026-11-05" }} />);
    expect(screen.getByTestId("adm-nightly-issues")).toBeInTheDocument();
    expect(screen.getByTestId("adm-ni-not-evaluated")).toBeInTheDocument();
    expect(screen.queryByTestId("adm-ni-leg")).toBeNull();
    expect(screen.queryByTestId("adm-ni-cron-at")).toBeNull();
    expect(screen.queryByTestId("adm-ni-non-session")).toBeNull();
    expect(screen.queryByTestId("adm-ni-refresh-failed")).toBeNull();
  });

  it("names no thesis: the thesis count is a number only", () => {
    // even a body carrying thesis rows (an older or wrong backend) renders no card name: only the count shows
    const leaky = { ...FULL, theses: [{ id: "t1", name: "Private Card Alpha" }] } as AdminNightlyIssuesOut;
    const { container } = render(<NightlyIssuesBlock issues={leaky} />);
    expect(container.textContent).not.toContain("Private Card Alpha");
    expect(screen.getByTestId("adm-ni-thesis-errors")).toHaveTextContent("2 whole theses");
  });
});

describe("NightlyIssuesBlock: a night short of closing prices", () => {
  it("shows the backend's line as it is, alone or with others", () => {
    const line = "Closing prices missing: 996 of 1780 companies had no close for Dec 17 at the night's run";
    render(<NightlyIssuesBlock issues={{ ...EMPTY, missing_closes: line }} />);
    expect(screen.getByTestId("adm-ni-missing-closes").textContent).toBe(line);
  });

  it("shows a night of closes from Massive.com on its own", () => {
    const line = "Yahoo had no close for Oct 21 for 56 of 100 companies at the night's run";
    render(<NightlyIssuesBlock issues={{ ...EMPTY, filled_closes: line }} />);
    expect(screen.getByTestId("adm-ni-filled-closes").textContent).toBe(line);
  });
});

describe("NightlyIssuesBlock: a skipped fundamentals refresh", () => {
  it("keeps the block up on its own, and reads as nothing when an older backend sends no list", () => {
    const { rerender } = render(
      <NightlyIssuesBlock issues={{ ...EMPTY, refresh_skipped: FULL.refresh_skipped }} />,
    );
    expect(screen.getByTestId("adm-ni-refresh-skipped")).toBeInTheDocument();
    expect(screen.queryByTestId("adm-ni-refresh-failed")).toBeNull();
    const older = { ...EMPTY, refresh_skipped: undefined } as unknown as AdminNightlyIssuesOut;
    rerender(<NightlyIssuesBlock issues={older} />);
    expect(screen.queryByTestId("adm-nightly-issues")).toBeNull();
  });
});

describe("NightlyIssuesBlock wording", () => {
  it("words a hand-run non-session no-op neutrally, never as the sidecar's calendar", () => {
    render(
      <NightlyIssuesBlock
        issues={{ ...EMPTY, non_session: { asof: "2026-11-07", at: "2026-11-08T03:30:00Z", shape: "catch-up", run_kind: "manual" } }}
      />,
    );
    const line = screen.getByTestId("adm-ni-non-session");
    expect(line).toHaveTextContent("A catch-up for 2026-11-07 did nothing: it is not a market session");
    expect(line).not.toHaveTextContent("sidecar");
  });

  it("shows a read error alone, and a newly missing company past the recent passes", () => {
    const { rerender } = render(<NightlyIssuesBlock issues={{ ...EMPTY, read_error: true }} />);
    expect(screen.getByTestId("adm-ni-read-error")).toBeInTheDocument();
    rerender(
      <NightlyIssuesBlock
        issues={{
          ...EMPTY,
          newly_missing: [{ security_id: "s3", ticker: "OLD", since: "2026-10-01", beyond_walk: true }],
        }}
      />,
    );
    expect(screen.getByTestId("adm-ni-newly-missing")).toHaveTextContent(
      "OLD · 404 on every recent pass, at least since the 2026-10-01 pass; fundamentals are stored",
    );
  });
});

describe("NoSecFactsLine", () => {
  it("is a quiet collapsed line, and absent when there are none", () => {
    const { container, rerender } = render(<NoSecFactsLine facts={null} />);
    expect(container).toBeEmptyDOMElement();
    rerender(<NoSecFactsLine facts={{ count: 0, companies: [] }} />);
    expect(container).toBeEmptyDOMElement();
    rerender(
      <NoSecFactsLine
        facts={{
          count: 2,
          companies: [
            { security_id: "a", ticker: "NFA", cik: "0000000009" },
            { security_id: "b", ticker: "GONE", decided: "wound_down" },
          ],
        }}
      />,
    );
    const line = screen.getByTestId("adm-no-sec-facts");
    expect(line).toHaveTextContent("2 companies have no SEC fundamentals");
    expect(line).toHaveTextContent("NFA · CIK 0000000009");
    expect(line).toHaveTextContent("GONE · decided: wound down");
    expect(line.querySelector(".adm-loud")).toBeNull();
    expect(line.querySelector("summary")).toHaveClass("adm-quiet");
  });
});

describe("NightlyIssuesBlock: new skipped filings", () => {
  it("shows one line per loss kind with new filings, linking to its list on the Issues tab", async () => {
    const { MemoryRouter } = await import("react-router");
    render(
      <MemoryRouter>
        <NightlyIssuesBlock
          issues={{
            ...EMPTY,
            skipped_filings_new: [{ kind: "form4_unparseable", label: "Form 4s that could not be read", new: 3 }],
          }}
        />
      </MemoryRouter>,
    );
    const line = screen.getByTestId("adm-ni-skipped");
    expect(line).toHaveTextContent("3 new: form 4s that could not be read on the 2026-11-06 pass");
    expect(line.querySelector("a")?.getAttribute("href")).toBe(
      "/admin/issues?sk.kind=form4_unparseable#adm-skipped-filings",
    );
  });

  it("stays hidden when no skipped filing is new", () => {
    const { container } = render(<NightlyIssuesBlock issues={{ ...EMPTY, skipped_filings_new: [] }} />);
    expect(container).toBeEmptyDOMElement();
  });
});
