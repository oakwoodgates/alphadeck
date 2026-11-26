import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { ThesisTab } from "../../nav";

const fx = vi.hoisted(() => ({
  unseenCounts: {} as Record<string, number>,
  thesis: {
    id: "t-nuke",
    name: "Nuclear Grid",
    narrative: "Power demand lifts nuclear supply.",
    ticker: null,
    segments: [],
    basket: [
      { ticker: "CCJ", role: "core", security_id: "s-ccj", detail: null, authored_by: "operator_set" },
    ],
    evidence: [],
    catalysts: [],
    kill_criteria: [],
    position: null,
  },
}));

vi.mock("../../api/hooks", () => ({
  useUserCompanyValues: () => ({ data: undefined, isLoading: false, error: null }),
  useUserThesisValues: () => ({ data: undefined, isLoading: false, error: null }),
  useRaiseFlag: () => ({ mutate: () => {}, reset: () => {}, isPending: false, isError: false, error: null }),
  useWithdrawFlag: () => ({ mutate: () => {}, reset: () => {}, isPending: false, isError: false, error: null }),
  useFundLaunches: () => ({ data: undefined, isLoading: false, error: null }),
  useThesis: () => ({ data: fx.thesis, isLoading: false, error: null }),
  useCall: () => ({ data: undefined, isLoading: false, error: null }),
  useWorkbenchScored: () => ({ data: { members: [] }, isLoading: false, error: null }),
  useDisplaySignals: () => ({ data: { members: [] }, isLoading: false, error: null }),
  useThesisDataFlags: () => ({ data: undefined, isLoading: false, error: null }),
  usePutCatalysts: () => ({ mutate: () => {}, isPending: false, isError: false, error: null }),
  usePutKillCriteria: () => ({ mutate: () => {}, isPending: false, isError: false, error: null }),
}));

vi.mock("../../api/buildHooks", () => ({
  useInboxCounts: () => ({
    data: { counts: fx.unseenCounts, unseen_counts: fx.unseenCounts },
    isLoading: false,
    error: null,
  }),
}));

vi.mock("../../build/BuildStudio", () => ({
  BuildStudio: (p: { thesisId: string; asof: string }) => (
    <div data-testid="mock-build-studio">
      BUILD STUDIO {p.thesisId} {p.asof}
    </div>
  ),
}));

import { Cockpit } from "../Cockpit";

function Harness({
  initialTab = "monitor",
  onNewThesis,
}: {
  initialTab?: ThesisTab;
  onNewThesis?: () => void;
}) {
  const [tab, setTab] = useState<ThesisTab>(initialTab);
  const [railOpen, setRailOpen] = useState(true);
  return (
    <Cockpit
      thesisId="t-nuke"
      asof="2026-09-08"
      onAsofChange={() => {}}
      selectedName={null}
      onSelectName={() => {}}
      railOpen={railOpen}
      onRailChange={setRailOpen}
      tab={tab}
      onTabChange={setTab}
      onNewThesis={onNewThesis}
    />
  );
}

beforeEach(() => {
  fx.unseenCounts = {};
});

describe("Cockpit — unified Build | Monitor tabs", () => {
  it("switches between Monitor and Build, hiding Call rail toggle and gating 'r' shortcut in Build", async () => {
    const user = userEvent.setup();
    render(<Harness />);

    // Monitor mode by default: Call rail toggle visible, BuildStudio unmounted
    const callBtn = screen.getByRole("button", { name: "Call" });
    expect(callBtn).toHaveAttribute("aria-expanded", "true");
    expect(screen.queryByTestId("mock-build-studio")).toBeNull();
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveAttribute("aria-selected", "true");

    // Pressing 'r' toggles the rail in Monitor mode
    fireEvent.keyDown(window, { key: "r" });
    expect(screen.getByRole("button", { name: "Call" })).toHaveAttribute("aria-expanded", "false");

    // Switch to Build tab: BuildStudio renders, Call toggle hides
    await user.click(screen.getByRole("tab", { name: /Build/ }));
    expect(screen.getByTestId("mock-build-studio")).toHaveTextContent("BUILD STUDIO t-nuke 2026-09-08");
    expect(screen.queryByRole("button", { name: "Call" })).toBeNull();

    // Pressing 'r' while in Build mode must NOT toggle the rail
    fireEvent.keyDown(window, { key: "r" });
    await user.click(screen.getByRole("tab", { name: "Monitor" }));
    expect(screen.getByRole("button", { name: "Call" })).toHaveAttribute("aria-expanded", "false");
  });

  it("shows the quiet Inbox (N) pill on Build only when unseen > 0 (WB#3)", () => {
    const { unmount } = render(<Harness />);
    expect(screen.queryByText(/Inbox \(/)).toBeNull();
    unmount();

    fx.unseenCounts = { "t-nuke": 4 };
    render(<Harness />);
    expect(screen.getByText("Inbox (4)")).toBeInTheDocument();
  });

  it("wires the quiet + New button when onNewThesis is provided", async () => {
    const onNew = vi.fn();
    const user = userEvent.setup();
    render(<Harness onNewThesis={onNew} />);
    await user.click(screen.getByRole("button", { name: "+ New" }));
    expect(onNew).toHaveBeenCalledTimes(1);
  });
});
