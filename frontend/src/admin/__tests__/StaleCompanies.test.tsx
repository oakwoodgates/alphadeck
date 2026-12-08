import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { StaleCompanyOut, StaleRowOut } from "../../api/hooks";
import { StaleCompanies } from "../StaleCompanies";
import { draftReady, reopenWords } from "../staleWords";

// The Stale companies tab over mocked hooks: nothing fires on mount (invariant #10: a proposal changes nothing),
// every decision confirms in two steps and needs a note, a decided company stays listed with Reopen (WB#1, WB#2).
// Generic fixture: ticker ZZGONE, a 15-12G filed after its last count.

const h = vi.hoisted(() => ({
  read: {} as Record<string, unknown>,
  decide: {} as Record<string, unknown>,
  reopen: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useStaleCompanies: () => h.read,
  useDecideStaleCompany: () => h.decide,
  useReopenStaleCompany: () => h.reopen,
}));

const m = () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null });
const SID = "00000000-0000-4000-8000-000000000001";

function company(over: Partial<StaleCompanyOut> = {}): StaleCompanyOut {
  return {
    security_id: SID,
    ticker: "ZZGONE",
    name: "Example Gone Co",
    cards: 2,
    pen_only: false,
    kind: "to_decide",
    shares: 12_000_000,
    shares_date: "2024-03-31",
    shares_source_ref: null,
    age_days: 700,
    limit_days: 548,
    no_count: false,
    withheld: false,
    cash_date: "2024-03-31",
    cash_age_days: 700,
    proposal: {
      reason: "deregistered",
      form: "15-12G",
      filed: "2024-06-11",
      accession: "0000000007-24-000009",
      url: "https://www.sec.gov/Archives/edgar/data/7/000000000724000009/",
    },
    standing: null,
    history: [],
    ...over,
  };
}

function row(over: Partial<StaleRowOut> = {}): StaleRowOut {
  return {
    id: "00000000-0000-4000-8000-0000000000d1",
    action: "withhold",
    reason: "deregistered",
    note: "Form 15 in 2024",
    decided_by: "steward@test.invalid",
    recorded_at: "2026-12-01T15:00:00Z",
    ...over,
  } as StaleRowOut;
}

const show = () =>
  render(
    <MemoryRouter>
      <StaleCompanies />
    </MemoryRouter>,
  );

beforeEach(() => {
  h.read = { data: { to_decide: [company()], decided: [], no_reason: [] }, isError: false, error: null };
  h.decide = m();
  h.reopen = m();
});

describe("StaleCompanies", () => {
  it("lists a company to decide with its proposal and evidence, and fires nothing on mount", () => {
    show();
    const r = within(screen.getByTestId("adm-stale-to-decide")).getByTestId("adm-stale-row");
    expect(r).toHaveTextContent("ZZGONE");
    expect(r).toHaveTextContent("12,000,000 shares as of 2024-03-31, 700 days old");
    expect(r).toHaveTextContent("cash figure dated 2024-03-31");
    expect(within(r).getByTestId("adm-stale-proposal")).toHaveTextContent("Form 15-12G filed 2024-06-11");
    expect(h.decide.mutate).not.toHaveBeenCalled();
  });

  it("keeps as final only after a note and a second click", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: "Keep as final…" }));
    const form = screen.getByTestId("adm-stale-confirm");
    const confirm = within(form).getByRole("button", { name: "Confirm: Keep as final" });
    expect(confirm).toBeDisabled(); // no note yet
    await userEvent.type(within(form).getByLabelText("note"), "Form 15 filed; this count is final");
    await userEvent.click(confirm);
    expect(h.decide.mutate).toHaveBeenCalledWith(
      {
        securityId: SID,
        body: { action: "keep", reason: "deregistered", note: "Form 15 filed; this count is final" },
      },
      expect.anything(),
    );
  });

  it("cancel leaves nothing sent", async () => {
    show();
    await userEvent.click(screen.getByRole("button", { name: "Withhold…" }));
    await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.queryByTestId("adm-stale-confirm")).toBeNull();
    expect(h.decide.mutate).not.toHaveBeenCalled();
  });

  it("keeps a decided company listed with its Reopen", async () => {
    h.read = {
      data: {
        to_decide: [],
        decided: [company({ kind: "decided", withheld: true, standing: row(), history: [row()] })],
        no_reason: [],
      },
      isError: false,
      error: null,
    };
    show();
    const r = within(screen.getByTestId("adm-stale-decided")).getByTestId("adm-stale-row");
    expect(r).toHaveTextContent("withheld: not shown");
    expect(within(r).getByTestId("adm-stale-standing")).toHaveTextContent("Withheld: deregistered");
    await userEvent.click(within(r).getByRole("button", { name: "Reopen…" }));
    const confirm = within(r).getByTestId("adm-stale-reopen-confirm");
    expect(confirm).toHaveTextContent("stays closed");
    expect(within(confirm).getByRole("link", { name: "company page" })).toHaveAttribute(
      "href",
      expect.stringContaining(SID),
    );
    await userEvent.click(within(r).getByRole("button", { name: "Confirm reopen" }));
    expect(h.reopen.mutate).toHaveBeenCalledWith({ decisionId: row().id }, expect.anything());
  });

  it("gives a recorded reason its own Reopen beside the decisions", async () => {
    const reason = row({ action: "reason", reason: "wound_down", note: null });
    h.read = {
      data: { to_decide: [company({ proposal: null, standing: reason, history: [reason] })], decided: [], no_reason: [] },
      isError: false,
      error: null,
    };
    show();
    expect(screen.getByRole("button", { name: "Keep as final…" })).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Reopen…" }));
    expect(screen.getByTestId("adm-stale-reopen-confirm")).toHaveTextContent("recorded reason (wound down or bankrupt)");
    await userEvent.click(screen.getByRole("button", { name: "Confirm reopen" }));
    expect(h.reopen.mutate).toHaveBeenCalledWith({ decisionId: reason.id }, expect.anything());
  });

  it("offers no Withhold when no count is shown", () => {
    h.read = {
      data: {
        to_decide: [company({ no_count: true, shares: null, shares_date: null, age_days: null })],
        decided: [],
        no_reason: [],
      },
      isError: false,
      error: null,
    };
    show();
    expect(screen.getByRole("button", { name: "Withhold…" })).toBeDisabled();
    expect(screen.getByTestId("adm-stale-row")).toHaveTextContent("no current SEC count");
  });
});

describe("draftReady", () => {
  const base = { action: "keep" as const, reason: "deregistered", note: "x", ticker: "", cik: "" };
  it("needs a permanent reason and a note for a decision, and a successor's ticker or CIK", () => {
    expect(draftReady(base)).toBe(true);
    expect(draftReady({ ...base, note: " " })).toBe(false);
    expect(draftReady({ ...base, reason: "late_filer" })).toBe(false);
    expect(draftReady({ ...base, action: "reason", reason: "late_filer", note: "" })).toBe(true);
    expect(draftReady({ ...base, action: "successor", reason: "succeeded" })).toBe(false);
    expect(draftReady({ ...base, action: "successor", reason: "succeeded", ticker: "NEW" })).toBe(true);
  });
});

describe("reopenWords", () => {
  const keep = row({ id: "k", action: "keep", reason: "wound_down", count_valid_from: "2024-03-31" });
  const reason = row({ id: "r", action: "reason", reason: "wound_down", note: null, count_valid_from: "2024-03-31" });
  it("promises the earlier reason only while it still stands", () => {
    const standing = company({ kind: "decided", standing: keep, history: [keep, reason] });
    expect(reopenWords(standing)).toContain("The reason recorded before it (wound down or bankrupt) stands again.");
    const undone = row({ id: "u", action: "reopen", reason: null, revokes: "r" });
    const gone = company({ kind: "decided", standing: keep, history: [keep, undone, reason] });
    expect(reopenWords(gone)).not.toContain("stands again");
    expect(reopenWords(gone)).toContain("returns to the share-count queue");
  });
});
