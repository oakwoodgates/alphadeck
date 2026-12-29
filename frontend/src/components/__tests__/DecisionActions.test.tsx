import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

// The network boundary, mocked: the decisions query + the post mutation. The state-appropriate
// action row, the gate's friction copy, the forms, and the voided-row rendering are the REAL
// component under test.
const h = vi.hoisted(() => ({
  decisions: { data: undefined as unknown },
  mutate: vi.fn(),
  post: { isPending: false, isError: false, error: null as unknown },
}));

vi.mock("../../api/hooks", () => ({
  useDecisions: () => h.decisions,
  usePostDecision: () => ({ mutate: h.mutate, ...h.post }),
}));

import type { CallCardResponse } from "../../api/hooks";
import { ClockProvider } from "../../clock";
import { DecisionActions } from "../DecisionActions";

// "Today" is PINNED for every test: the clock is frozen at LOCAL noon on a fixed day (beforeEach), so
// TODAY and the component's date at render are the same read by construction (rendered without the app's
// ClockProvider, the component falls back to the browser's todayISO(); the last block gives it the server's). Never a
// UTC-derived constant (it diverges from the form's local default near midnight in any non-UTC
// environment), and never todayISO() at module load: that is read at IMPORT, before the tests run, so
// a run crossing local midnight compares yesterday with today (the backend's 2026-10-16/17 shape).
// Only Date is faked; timers stay real so userEvent's internal delays still run.
const NOW = new Date(2026, 9, 16, 12, 0, 0); // local noon, 16 Oct 2026: TZ-safe, no midnight flip
const TODAY = "2026-10-16";

const base = {
  thesis_id: "t1",
  asof: TODAY,
  state: "warming",
  verdict: "not_yet",
  armed_security_id: null,
  armed_members: [],
  watch_members: [
    { security_id: "s-mu", ticker: "MU", triggers: [] },
    { security_id: "s-onto", ticker: "ONTO", triggers: [] },
  ],
} as unknown as CallCardResponse;

const armedCard = {
  ...base,
  state: "armed",
  verdict: "core_entry",
  armed_security_id: "s-mu",
  armed_members: [{ security_id: "s-mu", ticker: "MU", triggers: [] }],
} as unknown as CallCardResponse;

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(NOW);
  h.mutate.mockReset();
  h.decisions = { data: undefined };
  h.post = { isPending: false, isError: false, error: null };
});

afterEach(() => {
  vi.useRealTimers();
});

describe("DecisionActions — decision capture on the CallCard", () => {
  it("a not-yet state shows the GATE: friction copy + a logged override, and the take carries it", async () => {
    const user = userEvent.setup();
    render(<DecisionActions thesisId="t1" card={base} />);
    expect(screen.getByText(/withholding the go-signal/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Override — log an early entry/ }));
    // the v1 gate: the disagreement is named at the point of logging — display + record, no block
    expect(screen.getByText(/verdict is not-yet — logging this take as an override/)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Log take" }));
    expect(h.mutate).toHaveBeenCalledTimes(1);
    expect(h.mutate.mock.calls[0][0]).toMatchObject({ action: "take", decision_date: TODAY });
  });

  it("a back-dated take names the call of that date, never today's verdict", async () => {
    const user = userEvent.setup();
    render(<DecisionActions thesisId="t1" card={base} />);
    await user.click(screen.getByRole("button", { name: /Override — log an early entry/ }));
    fireEvent.change(screen.getByLabelText("decision date"), { target: { value: "2026-10-14" } });
    expect(screen.getByText(/logged with the call that stood on that date/)).toBeInTheDocument();
    expect(screen.queryByText(/logging this take as an override/)).toBeNull();
  });

  it("a refusal shows the server's reason and keeps the form", async () => {
    const user = userEvent.setup();
    const { rerender } = render(<DecisionActions thesisId="t1" card={base} />);
    await user.click(screen.getByRole("button", { name: /Override — log an early entry/ }));
    h.post = {
      isPending: false,
      isError: true,
      error: { detail: "that company is not on this card" },
    };
    rerender(<DecisionActions thesisId="t1" card={base} />);
    expect(
      screen.getByText("Couldn't log — that company is not on this card."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Log take" })).toBeInTheDocument();
  });

  it("armed shows the loud act; the name select defaults to the platform's headline", async () => {
    const user = userEvent.setup();
    render(<DecisionActions thesisId="t1" card={armedCard} />);
    expect(screen.queryByText(/withholding the go-signal/)).toBeNull(); // no gate when armed

    await user.click(screen.getByRole("button", { name: /Act — log the fill/ }));
    expect(screen.queryByText(/logging this take as an override/)).toBeNull(); // acting WITH the call
    expect(screen.getByLabelText("decision name")).toHaveValue("s-mu"); // the headline pick

    await user.type(screen.getByLabelText("decision shares"), "100");
    await user.type(screen.getByLabelText("decision price"), "483");
    await user.click(screen.getByRole("button", { name: "Log take" }));
    expect(h.mutate.mock.calls[0][0]).toMatchObject({
      action: "take",
      security_id: "s-mu",
      shares: 100,
      price: 483,
    });
  });

  it("managing offers Log exit → a close append", async () => {
    const user = userEvent.setup();
    render(
      <DecisionActions thesisId="t1" card={{ ...base, state: "managing" } as CallCardResponse} />,
    );
    await user.click(screen.getByRole("button", { name: "Log exit" }));
    await user.click(screen.getByRole("button", { name: "Log close" }));
    expect(h.mutate.mock.calls[0][0]).toMatchObject({ action: "close" });
  });

  it("pass is quiet, available, and logs a reason", async () => {
    const user = userEvent.setup();
    render(<DecisionActions thesisId="t1" card={base} />);
    await user.click(screen.getByRole("button", { name: /Pass \(logged\)/ }));
    await user.type(screen.getByLabelText("decision reason"), "agreed, waiting for volume");
    await user.click(screen.getByRole("button", { name: "Log pass" }));
    expect(h.mutate.mock.calls[0][0]).toMatchObject({
      action: "pass",
      reason: "agreed, waiting for volume",
    });
  });

  it("the log renders newest-first with the platform stance; voided rows gray but never vanish", () => {
    h.decisions = {
      data: [
        {
          id: "d2",
          action: "void",
          decision_date: TODAY,
          voids: "d1",
          voided: false,
          call_state: null,
          call_verdict: null,
        },
        {
          id: "d1",
          action: "take",
          decision_date: TODAY,
          shares: 10,
          price: 5,
          voided: true,
          call_state: "warming",
          call_verdict: "not_yet",
        },
      ],
    };
    render(<DecisionActions thesisId="t1" card={base} />);
    expect(screen.getByText("Decision log")).toBeInTheDocument();
    expect(screen.getByText("voided")).toBeInTheDocument(); // grayed tag — visible, not hidden
    expect(screen.getByText(/platform: not-yet/)).toBeInTheDocument(); // the gate's record, readable
    // the voided take offers no undo; the void row itself never does
    expect(screen.queryByRole("button", { name: /void this/ })).toBeNull();
  });

  it("undo appends a void pointing at the row (never a delete)", async () => {
    const user = userEvent.setup();
    h.decisions = {
      data: [
        {
          id: "d1",
          action: "take",
          decision_date: TODAY,
          voided: false,
          call_state: null,
          call_verdict: null,
        },
      ],
    };
    render(<DecisionActions thesisId="t1" card={base} />);
    await user.click(screen.getByRole("button", { name: "void this take" }));
    expect(h.mutate.mock.calls[0][0]).toMatchObject({ action: "void", voids: "d1" });
  });
});

// F1 — the decision is dated with the SERVER's today in market time (GET /clock via clock.ts), never the browser's:
// here the browser says the 16th but the server's market day is already the 17th (an evening in a zone west of the
// market), and the card is the current night's (the 16th, read live).
describe("DecisionActions — the server's date", () => {
  const server = {
    currentNight: "2026-10-16",
    marketToday: "2026-10-17",
    actionDay: "2026-10-19",
    failed: false,
  };

  it("defaults the decision date to the server's today and caps the picker there", async () => {
    const user = userEvent.setup();
    render(
      <ClockProvider value={server}>
        <DecisionActions thesisId="t1" card={base} />
      </ClockProvider>,
    );
    await user.click(screen.getByRole("button", { name: /Override — log an early entry/ }));
    const picker = screen.getByLabelText("decision date");
    expect(picker).toHaveValue("2026-10-17");
    expect(picker).toHaveAttribute("max", "2026-10-17");
    await user.click(screen.getByRole("button", { name: "Log take" }));
    expect(h.mutate.mock.calls[0][0]).toMatchObject({ action: "take", decision_date: "2026-10-17" });
  });
});
