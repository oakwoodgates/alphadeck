import { fireEvent, render, screen, within } from "@testing-library/react";
import { MemoryRouter, useLocation } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminSkipKindOut, AdminSkipRowsOut, AdminSkipsOut } from "../../api/hooks";
import { SkippedFilings, countWords, discoveryWords, partialWords } from "../SkippedFilings";

// The Skipped filings card over mocked reads, typed against the generated wire shapes (what
// backend/tests/app/test_admin_skips_api.py serves). The gates: only a NEW loss is loud; a correct skip is quiet;
// a pass from before the list says the list starts with the next run; a kind's list opens and closes (WB#1) with
// the view in the URL; every column header sorts; the filters reach the query; a partial catch-up pass is flagged
// above every count. Generic fixture names only.

const h = vi.hoisted(() => ({
  skips: {} as Record<string, unknown>,
  rows: {} as Record<string, unknown>,
  calls: [] as unknown[][],
}));
vi.mock("../../api/hooks", () => ({
  useAdminSkips: () => h.skips,
  useAdminSkipRows: (...args: unknown[]) => {
    h.calls.push(args);
    return h.rows;
  },
}));

const kind = (over: Partial<AdminSkipKindOut> = {}): AdminSkipKindOut => ({
  kind: "form4_unparseable",
  source: "nightly",
  label: "Form 4s that could not be read",
  detail: "Retried every night.",
  tone: "loss",
  total: 3,
  new: 0,
  rows_recorded: true,
  ...over,
});

const readout = (kinds: AdminSkipKindOut[]): AdminSkipsOut => ({
  asof: "2099-01-02",
  started_at: "2099-01-03T03:30:00Z",
  newer_unreadable: 0,
  partial: false,
  discovery_runs: 0,
  discovery_newest: null,
  discovery_unreadable: 0,
  discovery_no_ticker: 0,
  discovery_unchecked: 0,
  discovery_file_at: null,
  flag_inputs_asof: null,
  flag_inputs_error: null,
  kinds,
});

const rows = (over: Partial<AdminSkipRowsOut> = {}): AdminSkipRowsOut => ({
  kind: "form4_unparseable",
  label: "Form 4s that could not be read",
  asof: "2099-01-02",
  rows_recorded: true,
  partial: false,
  total: 2,
  matched: 2,
  page: 1,
  page_size: 25,
  forms: ["4", "4/A"],
  unreadable: 0,
  rows: [
    {
      row_id: "0000000101-26-000003",
      accession: "0000000101-26-000003",
      security_id: "s-1",
      ticker: "AAA",
      cik: "0000000101",
      form: "4",
      filed: "2026-03-01",
      other_cik: null,
      reason: "bad xml",
      new: true,
      filing_url: "https://www.sec.gov/Archives/edgar/data/101/000000010126000003/0000000101-26-000003-index.htm",
    },
    {
      row_id: "0000000202-26-000001",
      accession: "0000000202-26-000001",
      security_id: "s-2",
      ticker: "BBB",
      cik: "0000000202",
      form: "4/A",
      filed: "2026-01-05",
      other_cik: null,
      reason: "404",
      new: false,
      filing_url: null,
    },
  ],
  ...over,
});

let search = "";
function Where() {
  const loc = useLocation();
  search = loc.search;
  return null;
}

function renderCard(at = "/admin/issues") {
  return render(
    <MemoryRouter initialEntries={[at]}>
      <SkippedFilings />
      <Where />
    </MemoryRouter>,
  );
}

const CORRECT = kind({
  kind: "form4_other_issuer",
  label: "Form 4s about another company",
  tone: "correct",
  total: 1384,
  new: 12,
});

beforeEach(() => {
  h.skips = { data: readout([kind(), CORRECT]), isError: false, error: null };
  h.rows = { data: rows(), isError: false, error: null };
  h.calls = [];
  search = "";
});

describe("SkippedFilings", () => {
  it("says so plainly before any pass has recorded skips", () => {
    h.skips = { data: { asof: null, started_at: null, partial: false, kinds: [] }, isError: false, error: null };
    renderCard();
    expect(screen.getByTestId("adm-skipped-filings")).toHaveTextContent("No live pass has recorded");
  });

  it("one line per kind; standing is plain, a correct skip quiet, nothing loud without a new loss", () => {
    renderCard();
    expect(screen.getByTestId("adm-skip-kind-form4_unparseable")).toHaveTextContent("3 standing");
    expect(screen.getByTestId("adm-skip-kind-form4_unparseable")).not.toHaveTextContent("new");
    const correct = screen.getByTestId("adm-skip-kind-form4_other_issuer");
    expect(correct).toHaveTextContent("1384 standing · 12 new");
    expect(correct.dataset.loud).toBe("false"); // a new correct skip is never loud (WB#3)
    expect(document.querySelector(".adm-loud")).toBeNull();
  });

  it("a whole pass carries no partial flag", () => {
    renderCard("/admin/issues?sk.kind=form4_unparseable");
    expect(screen.queryByTestId("adm-skip-partial")).toBeNull();
    expect(screen.getByTestId("adm-skip-matched")).not.toHaveTextContent("partial");
  });

  it("a pass that walked only some theses is flagged above the counts and on the list", () => {
    h.skips = {
      data: { ...readout([kind()]), partial: true, theses_covered: 3, theses_total: 7 },
      isError: false,
      error: null,
    };
    h.rows = { data: rows({ partial: true }), isError: false, error: null };
    renderCard("/admin/issues?sk.kind=form4_unparseable");
    expect(screen.getByTestId("adm-skip-partial")).toHaveTextContent("this run walked 3 of 7 theses");
    expect(screen.getByTestId("adm-skip-matched")).toHaveTextContent("partial pass");
  });

  it("a new loss is loud", () => {
    h.skips = { data: readout([kind({ new: 2 }), CORRECT]), isError: false, error: null };
    renderCard();
    const line = screen.getByTestId("adm-skip-kind-form4_unparseable");
    expect(line.dataset.loud).toBe("true");
    expect(line.querySelector(".adm-loud")).not.toBeNull();
  });

  it("a pass from before the list says the list starts with the next run and offers no list", () => {
    h.skips = { data: readout([kind({ rows_recorded: false })]), isError: false, error: null };
    renderCard();
    expect(screen.getByTestId("adm-skip-not-recorded")).toHaveTextContent("the list starts with the next run");
    expect(screen.queryByTestId("adm-skip-toggle-form4_unparseable")).toBeNull();
  });

  it("opens a kind's list into the URL and closes it again (WB#1)", () => {
    renderCard();
    expect(screen.queryByTestId("adm-skip-list")).toBeNull();
    fireEvent.click(screen.getByTestId("adm-skip-toggle-form4_unparseable"));
    expect(search).toContain("sk.kind=form4_unparseable");
    const table = screen.getByTestId("adm-skip-table");
    expect(within(table).getAllByTestId("adm-skip-row")).toHaveLength(2);
    expect(within(table).getByText("0000000101-26-000003 ↗").closest("a")?.dataset.destination).toBe("sec");
    expect(within(table).getByText("0000000202-26-000001").closest("a")).toBeNull(); // no URL: plain text
    fireEvent.click(screen.getByTestId("adm-skip-toggle-form4_unparseable"));
    expect(search).not.toContain("sk.kind");
    expect(screen.queryByTestId("adm-skip-list")).toBeNull();
  });

  it("every column header sorts, and the same header flips", () => {
    renderCard("/admin/issues?sk.kind=form4_unparseable");
    for (const col of ["company", "cik", "form", "filed", "accession", "reason", "new"]) {
      expect(screen.getByTestId(`adm-skip-sort-${col}`)).toBeInTheDocument();
    }
    fireEvent.click(screen.getByTestId("adm-skip-sort-company"));
    expect(search).toContain("sk.sort=company");
    fireEvent.click(screen.getByTestId("adm-skip-sort-company"));
    expect(search).toContain("sk.dir=desc");
    const last = h.calls[h.calls.length - 1];
    expect(last[0]).toBe("form4_unparseable");
    expect(last[1]).toMatchObject({ sort: "company", dir: "desc", page: 1 });
  });

  it("a correct kind shows who the filing belongs to, not a reason", () => {
    h.skips = { data: readout([kind(), CORRECT]), isError: false, error: null };
    renderCard("/admin/issues?sk.kind=form4_other_issuer");
    expect(screen.getByTestId("adm-skip-sort-other_cik")).toBeInTheDocument();
    expect(screen.queryByTestId("adm-skip-sort-reason")).toBeNull();
  });

  it("the filters reach the server query and clear in one click", () => {
    renderCard("/admin/issues?sk.kind=form4_unparseable");
    fireEvent.change(screen.getByTestId("adm-skip-q"), { target: { value: "bbb" } });
    fireEvent.change(screen.getByTestId("adm-skip-form"), { target: { value: "4/A" } });
    fireEvent.change(screen.getByTestId("adm-skip-since"), { target: { value: "2026-01-01" } });
    fireEvent.change(screen.getByTestId("adm-skip-until"), { target: { value: "2026-02-01" } });
    fireEvent.click(screen.getByTestId("adm-skip-new"));
    const last = h.calls[h.calls.length - 1][1];
    expect(last).toMatchObject({ q: "bbb", form: "4/A", since: "2026-01-01", until: "2026-02-01", new_only: true });
    fireEvent.click(screen.getByTestId("adm-skip-clear"));
    expect(search).toBe("?sk.kind=form4_unparseable");
  });

  it("companies discovery found with no entry show with their own columns, before any pass has run", () => {
    const missing = kind({
      kind: "discovery_no_entry",
      source: "discovery",
      label: "Listed companies discovery found that are not in the company list",
      total: 2,
      new: 1,
    });
    h.skips = {
      data: { ...readout([missing]), asof: null, started_at: null, discovery_runs: 3 },
      isError: false,
      error: null,
    };
    h.rows = {
      data: rows({
        rows: [
          {
            row_id: "cik:0000000808",
            accession: "0000000808-26-000001",
            security_id: null,
            name: "Stray Widgets Inc",
            ticker: "SWGT",
            cik: "0000000808",
            found_by: "SPAC radar, filing search",
            last_found: "2026-05-02",
            form: "10-K",
            filed: "2026-03-04",
            new: true,
            filing_url: null,
          },
          { row_id: "ticker:WGLY", name: "Widget Lattice Fund", ticker: "WGLY", new: false, filing_url: null },
        ],
      }),
      isError: false,
      error: null,
    };
    renderCard("/admin/issues?sk.kind=discovery_no_entry");
    const block = screen.getByTestId("adm-skip-discovery");
    expect(block).toHaveTextContent("From 3 discovery runs; new means first found by the newest run.");
    expect(screen.getByTestId("adm-skip-kind-discovery_no_entry").dataset.loud).toBe("true");
    const [first] = within(block).getAllByTestId("adm-skip-row");
    expect(first).toHaveTextContent("Stray Widgets IncSWGT0000000808SPAC radar, filing search2026-05-02");
    expect(within(first).queryByRole("link")).toBeNull(); // no company page exists for it
    expect(screen.getByTestId("adm-skip-matched")).toHaveTextContent("2 companies");
    for (const col of ["name", "found_by", "last_found"]) {
      fireEvent.click(screen.getByTestId(`adm-skip-sort-${col}`));
      expect(search).toContain(`sk.sort=${col}`);
    }
    expect(screen.queryByTestId("adm-skip-sort-reason")).toBeNull();
  });

  it("filers with no listed stock are one quiet count with no list", () => {
    const none = kind({ kind: "discovery_no_entry", source: "discovery", tone: "loss", total: 0, new: 0 });
    h.skips = {
      data: {
        ...readout([none]),
        discovery_runs: 1,
        discovery_no_ticker: 1741,
        discovery_file_at: "2026-05-03T01:00:00Z",
      },
      isError: false,
      error: null,
    };
    renderCard();
    const line = screen.getByTestId("adm-skip-no-ticker");
    expect(line).toHaveTextContent("1,741 other filers with no listed stock matched in SEC's ticker file (copy of 2026-05-03)");
    expect(line).toHaveClass("adm-quiet");
    expect(within(line).queryByRole("button")).toBeNull();
    expect(screen.getByTestId("adm-skip-kind-discovery_no_entry").dataset.loud).toBe("false");
    expect(screen.queryByTestId("adm-skip-unchecked")).toBeNull();
  });

  it("an unreadable ticker file says it could not check, never zero or no listed stock", () => {
    const none = kind({
      kind: "discovery_no_entry",
      source: "discovery",
      tone: "loss",
      total: 0,
      new: 0,
      rows_recorded: false,
    });
    h.skips = {
      data: { ...readout([none]), discovery_runs: 1, discovery_unchecked: 12 },
      isError: false,
      error: null,
    };
    renderCard();
    expect(screen.getByTestId("adm-skip-unchecked")).toHaveTextContent(
      "Could not check: SEC's ticker file is missing or unreadable, so 12 filers",
    );
    expect(screen.queryByTestId("adm-skip-kind-discovery_no_entry")).toBeNull();
    expect(screen.queryByTestId("adm-skip-no-ticker")).toBeNull();
  });

  it("has no control that changes data", () => {
    renderCard("/admin/issues?sk.kind=form4_unparseable");
    const labels = screen.getAllByRole("button").map((b) => b.textContent ?? "");
    expect(labels.every((t) => /hide list|show list|Prev|Next|Company|CIK|Form|Filed|Accession|Why|New|clear/.test(t))).toBe(
      true,
    );
  });
});

describe("countWords", () => {
  it("names the new part only when there is one", () => {
    expect(countWords({ total: 5, new: 0 })).toBe("5 standing");
    expect(countWords({ total: 5, new: 2 })).toBe("5 standing · 2 new");
  });
});

describe("discoveryWords", () => {
  it("says when nothing is recorded and counts what could not be read", () => {
    expect(discoveryWords({ discovery_runs: 0, discovery_unreadable: 0 })).toContain("No discovery run");
    expect(discoveryWords({ discovery_runs: 1, discovery_unreadable: 2 })).toContain(
      "From 1 discovery run; new means first found by the newest run. 2 stored lists or rows could not be read.",
    );
  });
});

describe("partialWords", () => {
  it("is null for a whole pass and names the coverage when it is known", () => {
    expect(partialWords({ partial: false, theses_covered: 7, theses_total: 7 })).toBeNull();
    expect(partialWords({ partial: true, theses_covered: 1, theses_total: 2 })).toContain("walked 1 of 2 theses");
    expect(partialWords({ partial: true, theses_covered: null, theses_total: null })).toContain("only some theses");
  });

  describe("data flag inputs that could not be read", () => {
    const FLAGS = kind({
      kind: "flag_fundamentals_unread",
      source: "flags",
      label: "Fundamentals checks",
      total: 2,
      new: 1,
    });

    it("says every input was read, quietly, and that no pass has checked before the first", () => {
      renderCard();
      expect(screen.getByTestId("adm-skip-flags")).toHaveTextContent("No live pass has checked them yet");
    });

    it("one line for the kind, loud for a new one, and its list by file with no filing filters", () => {
      h.skips = {
        data: { ...readout([kind(), CORRECT, FLAGS]), flag_inputs_asof: "2099-01-02" },
        isError: false,
        error: null,
      };
      const base = rows().rows[0]!;
      h.rows = {
        data: rows({
          kind: FLAGS.kind,
          label: FLAGS.label,
          rows: [
            { ...base, row_id: "r1", accession: null, form: null, filed: null, source: "companyfacts/CIK1.json", reason: "damaged" },
            { ...base, row_id: "r2", accession: null, form: null, filed: null, security_id: null, ticker: null, cik: null, source: "20990102.json", reason: "unread", new: false },
          ],
        }),
        isError: false,
        error: null,
      };
      renderCard();
      const section = screen.getByTestId("adm-skip-flags");
      const line = within(section).getByTestId("adm-skip-kind-flag_fundamentals_unread");
      expect(line).toHaveTextContent("1 new");
      expect(line.dataset.loud).toBe("true");
      fireEvent.click(within(line).getByRole("button"));
      expect(within(section).getAllByTestId("adm-skip-row")).toHaveLength(2);
      expect(section).toHaveTextContent("companyfacts/CIK1.json");
      expect(section).toHaveTextContent("not one company's");
      expect(screen.queryByTestId("adm-skip-form")).toBeNull();
      fireEvent.click(within(section).getByRole("button", { name: /File or record/ }));
      expect(search).toContain("source");
    });

    it("a job's damaged run record is loud, listed by job and file, and absent when there is none", () => {
      const RUNS = kind({ kind: "run_file_unread", source: "runs", label: "Job run records", total: 0, new: 0 });
      h.skips = { data: readout([kind(), RUNS]), isError: false, error: null };
      const { unmount } = renderCard();
      expect(screen.queryByTestId("adm-skip-runs")).toBeNull();
      expect(screen.queryByTestId("adm-skip-run-gap")).toBeNull();
      unmount();

      h.skips = {
        data: { ...readout([kind(), { ...RUNS, total: 1 }]), newer_unreadable: 1 },
        isError: false,
        error: null,
      };
      const base = rows().rows[0]!;
      h.rows = {
        data: rows({
          kind: RUNS.kind,
          label: RUNS.label,
          rows: [{ ...base, name: "Onboarding job", source: "onboard_runs/20990102T030000Z.json", last_found: "2099-01-02" }],
        }),
        isError: false,
        error: null,
      };
      renderCard();
      expect(screen.getByTestId("adm-skip-run-gap")).toHaveTextContent("showing the run before it");
      const section = screen.getByTestId("adm-skip-runs");
      const line = within(section).getByTestId("adm-skip-kind-run_file_unread");
      expect(line.dataset.loud).toBe("true");
      fireEvent.click(within(line).getByRole("button"));
      expect(within(section).getByTestId("adm-skip-row")).toHaveTextContent(
        "Onboarding job2099-01-02onboard_runs/20990102T030000Z.json",
      );
      expect(screen.queryByTestId("adm-skip-form")).toBeNull();
      fireEvent.click(within(section).getByRole("button", { name: /Run started/ }));
      expect(search).toContain("last_found");
    });

    it("a failed newer check says so beside the older rows", () => {
      h.skips = {
        data: { ...readout([kind()]), flag_inputs_asof: "2099-01-02", flag_inputs_error: "RuntimeError: x" },
        isError: false,
        error: null,
      };
      renderCard();
      expect(screen.getByTestId("adm-skip-flags")).toHaveTextContent("The last run could not check: RuntimeError: x");
    });
  });
});
