import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminInsiderHistoryFlagOut } from "../../api/hooks";
import { draftReady, InsiderHistoryFlags, NOTE_MAX } from "../InsiderHistoryFlags";

// The Insiders tab's "Insider history flags" card over mocked hooks: nothing fires on mount (invariant #10), Set
// sends the typed ticker, cutoff and note, a standing flag has its Undo beside it (WB#1), an undone flag stays
// listed with Set again, which prefills the form (WB#2). Generic fixture: ticker ZZTRA, cutoff 2025-06-01.

const h = vi.hoisted(() => ({
  read: {} as Record<string, unknown>,
  set: {} as Record<string, unknown>,
  undo: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useInsiderHistoryFlags: () => h.read,
  useSetInsiderHistoryFlag: () => h.set,
  useUndoInsiderHistoryFlag: () => h.undo,
}));

const m = () => ({ mutate: vi.fn(), isPending: false, isError: false, error: null });

function flag(over: Partial<AdminInsiderHistoryFlagOut> = {}): AdminInsiderHistoryFlagOut {
  return {
    id: "00000000-0000-4000-8000-0000000000a1",
    security_id: "00000000-0000-4000-8000-000000000001",
    ticker: "ZZTRA",
    name: "Example Tracker Co Series A",
    cutoff: "2025-06-01",
    note: "One filer, several tracking stocks.",
    reason: "Insider rows dated before 2025-06-01 may include trades in other securities of the same issuer.",
    set_by: "steward@test.invalid",
    set_at: "2026-12-01T15:00:00Z",
    standing: true,
    undone_at: null,
    undone_by: null,
    ...over,
  };
}

beforeEach(() => {
  h.read = { data: { flags: [] }, isError: false, error: null };
  h.set = m();
  h.undo = m();
});

describe("InsiderHistoryFlags", () => {
  it("renders the empty card with its form and fires nothing on mount", () => {
    render(<InsiderHistoryFlags />);
    expect(screen.getByText("Insider history flags")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Set flag" })).toBeDisabled();
    expect(screen.queryByTestId("adm-insider-history-standing")).toBeNull();
    expect(h.set.mutate).not.toHaveBeenCalled();
    expect(h.undo.mutate).not.toHaveBeenCalled();
  });

  it("sets the flag from the typed ticker, cutoff and note", async () => {
    render(<InsiderHistoryFlags />);
    await userEvent.type(screen.getByLabelText("ticker"), "ZZTRA");
    await userEvent.type(screen.getByLabelText("cutoff"), "2025-06-01");
    await userEvent.type(screen.getByLabelText("note"), "Mixed before the split-off");
    await userEvent.click(screen.getByRole("button", { name: "Set flag" }));
    expect(h.set.mutate).toHaveBeenCalledWith(
      { ticker: "ZZTRA", cutoff: "2025-06-01", note: "Mixed before the split-off" },
      expect.anything(),
    );
  });

  it("lists a standing flag with its Undo", async () => {
    h.read = { data: { flags: [flag()] }, isError: false, error: null };
    render(<InsiderHistoryFlags />);
    const r = within(screen.getByTestId("adm-insider-history-standing")).getByTestId("adm-insider-history-row");
    expect(r).toHaveTextContent("ZZTRA");
    expect(r).toHaveTextContent("before 2025-06-01 in doubt");
    expect(r).toHaveTextContent("One filer, several tracking stocks.");
    await userEvent.click(within(r).getByRole("button", { name: "Undo" }));
    expect(h.undo.mutate).toHaveBeenCalledWith({ flagId: flag().id });
  });

  it("keeps an undone flag listed, grayed, and Set again prefills the form without sending", async () => {
    h.read = {
      data: { flags: [flag({ standing: false, undone_at: "2026-12-02T15:00:00Z", undone_by: "steward@test.invalid" })] },
      isError: false,
      error: null,
    };
    render(<InsiderHistoryFlags />);
    const r = within(screen.getByTestId("adm-insider-history-undone")).getByTestId("adm-insider-history-row");
    expect(r).toHaveClass("adm-quiet");
    expect(r).toHaveTextContent("(undone)");
    expect(within(r).queryByRole("button", { name: "Undo" })).toBeNull();
    await userEvent.click(within(r).getByRole("button", { name: "Set again" }));
    expect(screen.getByLabelText("ticker")).toHaveValue("ZZTRA");
    expect(screen.getByLabelText("cutoff")).toHaveValue("2025-06-01");
    expect(screen.getByLabelText("note")).toHaveValue("One filer, several tracking stocks.");
    expect(h.set.mutate).not.toHaveBeenCalled();
  });

  it("shows a refused write's error", () => {
    h.set = { ...m(), isError: true, error: { detail: "ZZTRA already carries an insider history flag; undo it first" } };
    render(<InsiderHistoryFlags />);
    expect(screen.getByText(/undo it first/)).toBeInTheDocument();
  });

  it("is ready only with a ticker, a full date and a note within the limit", () => {
    const ok = { ticker: "ZZTRA", cutoff: "2025-06-01", note: "x" };
    expect(draftReady(ok)).toBe(true);
    expect(draftReady({ ...ok, ticker: " " })).toBe(false);
    expect(draftReady({ ...ok, cutoff: "" })).toBe(false);
    expect(draftReady({ ...ok, note: "  " })).toBe(false);
    expect(draftReady({ ...ok, note: "x".repeat(NOTE_MAX + 1) })).toBe(false);
  });
});
