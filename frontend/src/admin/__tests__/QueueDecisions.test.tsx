import { render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { QueueDecisionsOut } from "../../api/hooks";
import { QueueDecisions, weekLabel, weekWords } from "../QueueDecisions";

// Steward decisions per week over a mocked read, typed against the generated wire shape (QueueDecisionsOut, the
// object GET /admin/queue-decisions returns in backend/tests/app/test_admin_queues.py). The gates: a counted queue
// shows its made and undone counts per week; a queue that cannot be counted shows the server's reason and no
// number; nothing is loud (#7).

const h = vi.hoisted(() => ({ q: {} as Record<string, unknown> }));

vi.mock("../../api/hooks", () => ({ useQueueDecisions: () => h.q }));

const WEEKS = ["2026-11-16", "2026-11-23", "2026-11-30"];

const readout = (): QueueDecisionsOut => ({
  weeks: WEEKS,
  time_zone: "America/New_York",
  queues: [
    {
      key: "shared_facts",
      label: "Shared facts",
      countable: true,
      reason: null,
      tables: ["platform_value_decision"],
      weeks: [
        { week_start: "2026-11-16", made: 0, undone: 0 },
        { week_start: "2026-11-23", made: 4, undone: 1 },
        { week_start: "2026-11-30", made: 2, undone: 0 },
      ],
    },
    {
      key: "onboarding",
      label: "Onboarding",
      countable: false,
      reason: "Not counted: a retry updates the queue row in place and leaves no decision row.",
      tables: ["security_onboarding"],
      weeks: [],
    },
  ],
});

describe("QueueDecisions (the card under Owed on the Overview)", () => {
  beforeEach(() => {
    h.q = { data: readout(), isError: false, error: null };
  });

  it("shows a counted queue's decisions and undos by week, quietly", () => {
    render(<QueueDecisions />);
    const card = screen.getByTestId("adm-decisions");
    expect(card).toHaveTextContent("over the last 3 weeks");
    expect(card).toHaveTextContent("America/New_York");
    expect(screen.getAllByRole("columnheader").map((c) => c.textContent)).toEqual([
      "Queue",
      "Nov 16",
      "Nov 23",
      "Nov 30",
    ]);
    const cells = within(screen.getByTestId("adm-decisions-shared_facts")).getAllByRole("cell");
    expect(cells.map((c) => c.textContent)).toEqual(["·", "4 · 1 undone", "2"]);
    expect(document.querySelector(".adm-loud")).toBeNull();
  });

  it("shows the reason, and no number, for a queue that cannot be counted", () => {
    render(<QueueDecisions />);
    const row = screen.getByTestId("adm-decisions-onboarding");
    expect(row).toHaveTextContent("Not counted: a retry updates the queue row in place");
    expect(row.textContent).not.toMatch(/\d/);
  });

  it("keeps each queue label a row header, with the class that sets it left, plain and on one line", () => {
    render(<QueueDecisions />);
    for (const [key, label] of [
      ["shared_facts", "Shared facts"],
      ["onboarding", "Onboarding"],
    ]) {
      const head = within(screen.getByTestId(`adm-decisions-${key}`)).getByRole("rowheader");
      expect(head).toHaveTextContent(label);
      expect(head.tagName).toBe("TH");
      expect(head).toHaveAttribute("scope", "row");
      expect(head).toHaveClass("adm-decisions-label");
    }
    // the reason cell keeps its own class and does not take the no-wrap one
    const reason = within(screen.getByTestId("adm-decisions-onboarding")).getByRole("cell");
    expect(reason).not.toHaveClass("adm-decisions-label");
  });

  it("renders nothing before the read lands, and the server's sentence when it fails", () => {
    h.q = { data: undefined, isError: false, error: null };
    const { container, rerender } = render(<QueueDecisions />);
    expect(container).toBeEmptyDOMElement();
    h.q = { data: undefined, isError: true, error: { detail: "steward only" } };
    rerender(<QueueDecisions />);
    expect(screen.getByTestId("adm-decisions")).toHaveTextContent("steward only");
  });

  it("words a week and a cell", () => {
    expect(weekLabel("2026-11-30")).toBe("Nov 30");
    expect(weekWords(0, 0)).toBe("·");
    expect(weekWords(3, 0)).toBe("3");
    expect(weekWords(0, 2)).toBe("0 · 2 undone");
  });
});
