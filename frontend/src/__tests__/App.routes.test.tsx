import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { lazy } from "react";
import { MemoryRouter, useLocation, useNavigate } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../App";
import type { DashboardEntry, DashboardProps, RegisteredDashboard } from "../dashboards/registry";
import { todayISO } from "../util/format";

// The route-mapping suite. The pages are stubbed — each renders its `header` slot (the real shared
// AppHeader) plus its key props as text and its own onSelect button — so what's under test is App's
// URL ↔ props translation AND the shared top-nav wiring: paths render the right page, params reach
// props, and AppHeader's links move the URL (carrying ?asof=). Page internals have their own suites.
// The Board is the home dashboard: `/` and /dashboards/board render the REAL registry entry and its real
// wrapper (dashboards/board/BoardDashboard) inside the real shell; only the Board component under it is
// stubbed (its own suites in board/__tests__ cover it).

const h = vi.hoisted(() => ({
  theses: {
    isLoading: false,
    error: null as unknown,
    data: [{ id: "t-1", name: "Thesis One" }] as unknown,
  },
  // the dashboards registry, mutated IN PLACE per test (the mock holds this array's reference); reset to
  // the real Board entry before each test, like the real registry's first line
  dashboards: [] as unknown[],
  // HOME_DASHBOARD, read through a getter so a test can point Home at another slug
  home: "board",
  // F1 — the server's clock (GET /clock): the default as-of is its current night, never the browser's date
  clock: { isPending: false, data: undefined as unknown },
  // the login door (docs/AUTH.md): the signed-in user from GET /auth/me; a steward, so every tab renders
  me: { isPending: false, data: undefined as unknown },
  // Build Studio read for /thesis/:thesisId/upgrade
  buildStudio: {
    isLoading: false,
    isError: false,
    data: undefined as unknown,
  },
}));

vi.mock("../api/buildHooks", () => ({
  useBuildStudio: () => h.buildStudio,
}));

vi.mock("../api/hooks", () => ({
  useTheses: () => h.theses,
  useClock: () => h.clock,
  useMe: () => h.me,
  useLogout: () => ({ isPending: false, mutate: () => undefined }),
  useDecisions: () => ({ data: [], isLoading: false, error: null }),
  useMemberPanel: () => ({
    isLoading: false,
    isPending: false,
    isError: false,
    isPlaceholderData: false,
    data: undefined,
  }),
  useEpisodePriceWindow: () => ({
    isLoading: false,
    isError: false,
    data: undefined,
  }),
}));

const STEWARD = {
  id: "u-1",
  email: "steward@example.test",
  display_name: "Steward",
  role: "super_admin",
  workspace_id: "00000000-0000-0000-0000-000000000001",
};

// A server clock whose current night is NOT the browser's date, so a default as-of read off the browser would show.
const SERVER_CLOCK = {
  current_night: "2026-10-26",
  action_day: "2026-10-27",
  market_today: "2026-10-27",
  market_tz: "America/New_York",
};

vi.mock("../dashboards/registry", () => ({
  DASHBOARDS: h.dashboards,
  get HOME_DASHBOARD() {
    return h.home;
  },
}));

// The real registry, for its Board entry and its home slug (vi.importActual skips the mock above).
const REAL = await vi.importActual<typeof import("../dashboards/registry")>("../dashboards/registry");
const BOARD = REAL.DASHBOARDS.find((d) => d.slug === "board") as DashboardEntry;
const COCKPIT_DASH = REAL.DASHBOARDS.find((d) => d.slug === "cockpit") as DashboardEntry;

// A fake dashboard body: its props as text and an onSelectThesis button — the shell + route wiring is what's
// under test, not any real dashboard.
function FakeBody(p: DashboardProps) {
  return (
    <div>
      <h2>FAKE BODY</h2>
      <span data-testid="dash-asof">{p.asof}</span>
      <button onClick={() => p.onSelectThesis("t-9", "HIMS")}>dash-select</button>
    </div>
  );
}

const FAKE: RegisteredDashboard = {
  slug: "fake-dash",
  order: 1000,
  label: "Fake Dash",
  description: "One fake dashboard for the route tests.",
  status: "experimental",
  asofAware: true,
  thumbnail: "/assets/fake-thumbnail.svg",
  component: lazy(() => Promise.resolve({ default: FakeBody })),
};

const FAKE_NOW: DashboardEntry = {
  slug: "fake-now",
  order: 1010,
  label: "Fake Now",
  description: "A fake now view.",
  status: "experimental",
  asofAware: false,
  component: lazy(() => Promise.resolve({ default: FakeBody })),
};

/* eslint-disable @typescript-eslint/no-explicit-any */
vi.mock("../board/Board", () => ({
  Board: (p: any) => (
    <div>
      {p.header}
      <h2>BOARD</h2>
      <span data-testid="board-asof">{p.asof}</span>
      <button onClick={() => p.onSelect("t-9")}>board-select</button>
      <button onClick={() => p.onSelect("t-9", "HIMS")}>board-select-name</button>
    </div>
  ),
}));

vi.mock("../radar/Radar", () => ({
  Radar: (p: any) => (
    <div>
      {p.header}
      <h1>RADAR</h1>
    </div>
  ),
}));

// The Admin page: its header, the active tab, and two buttons calling onSelectTab (the page's own suite,
// admin/__tests__/Admin.test.tsx, renders the real tabs). The company page stands in for /admin/facts/:id.
vi.mock("../admin/Admin", () => ({
  Admin: (p: any) => (
    <div>
      {p.header}
      <h1>ADMIN</h1>
      <span data-testid="admin-tab">{p.tab}</span>
      <button onClick={() => p.onSelectTab("insiders")}>pick-insiders</button>
      <button onClick={() => p.onSelectTab("runs-backups")}>pick-runs-backups</button>
    </div>
  ),
}));
vi.mock("../admin/CompanyFacts", () => ({
  CompanyFacts: (p: any) => (
    <div>
      {p.header}
      <h1>COMPANY FACTS</h1>
      <span data-testid="company-id">{p.securityId}</span>
    </div>
  ),
}));

vi.mock("../scoreboard/Scoreboard", () => ({
  Scoreboard: (p: any) => (
    <div>
      {p.header}
      <h1>SCOREBOARD</h1>
      <span data-testid="sb-asof">{p.asof}</span>
      <span data-testid="sb-edition">{String(p.edition)}</span>
      <button onClick={() => p.onEditionChange(1)}>sb-pick-edition-1</button>
      <button onClick={() => p.onEditionChange(0)}>sb-pick-edition-0</button>
      <button onClick={() => p.onSelect("t-9", "HIMS")}>sb-select</button>
      <button onClick={() => p.onSelect("t-9")}>sb-select-bare</button>
    </div>
  ),
}));

vi.mock("../build/PlaybooksPage", () => ({
  PlaybooksPage: (p: any) => (
    <div>
      <h1>PLAYBOOKS</h1>
      <span data-testid="pb-id">{p.playbookId ?? ""}</span>
      <span data-testid="pb-asof">{p.asof ?? ""}</span>
      <button onClick={() => p.onOpenPlaybook?.("pb-42")}>pb-open-42</button>
      <button onClick={() => p.onOpenPlaybook?.(null)}>pb-back-all</button>
      <button onClick={() => p.onSelectThesis?.("t-9", "monitor")}>pb-open-monitor</button>
      <button onClick={() => p.onSelectThesis?.("t-9", "build")}>pb-open-build</button>
    </div>
  ),
}));

vi.mock("../build/BlueprintWizard", () => ({
  BlueprintWizard: (p: any) => (
    <div data-testid="blueprint-wizard">
      <h2>BLUEPRINT WIZARD</h2>
      <span data-testid="bw-mode">{p.mode ?? ""}</span>
      <span data-testid="bw-layout">{p.layout ?? "page"}</span>
      <span data-testid="bw-existing">{p.existingThesisId ?? ""}</span>
      <span data-testid="bw-name">{p.initialName ?? ""}</span>
      <span data-testid="bw-tickers">{(p.initialAnchorTickers ?? []).join(",")}</span>
      <span data-testid="bw-etfs">{(p.initialAnchorEtfs ?? []).join(",")}</span>
      <span data-testid="bw-terms">{(p.initialSeedTerms ?? []).join(",")}</span>
      <button onClick={() => p.onCreated?.({ primaryThesisId: "t-new", playbookId: null })}>
        bw-create-card
      </button>
      <button onClick={() => p.onCreated?.({ primaryThesisId: "t-new", playbookId: "pb-new" })}>
        bw-create-playbook
      </button>
      {p.onClose && <button onClick={() => p.onClose?.()}>bw-close</button>}
    </div>
  ),
}));

vi.mock("../cockpit/Cockpit", () => ({
  Cockpit: (p: any) => (
    <div>
      {p.header}
      <h1>COCKPIT</h1>
      <span data-testid="cp-thesis">{p.thesisId}</span>
      <span data-testid="cp-asof">{p.asof}</span>
      <span data-testid="cp-name">{p.selectedName ?? ""}</span>
      <span data-testid="cp-rail">{String(p.railOpen)}</span>
      <span data-testid="cp-tab">{p.tab ?? "monitor"}</span>
      <span data-testid="cp-embedded">{String(Boolean(p.embedded))}</span>
      <button onClick={() => p.onBack?.()}>cp-back</button>
      <button onClick={() => p.onAsofChange("2026-06-01")}>cp-scrub</button>
      <button onClick={() => p.onSelectName("XE")}>cp-pick-xe</button>
      <button onClick={() => p.onSelectName(null)}>cp-clear-name</button>
      <button onClick={() => p.onRailChange(false)}>cp-rail-close</button>
      <button onClick={() => p.onRailChange(true)}>cp-rail-open</button>
      <button onClick={() => p.onTabChange?.("build")}>cp-tab-build</button>
      <button onClick={() => p.onTabChange?.("monitor")}>cp-tab-monitor</button>
      <button onClick={() => p.onNewThesis?.()}>cp-new-thesis</button>
      <button onClick={() => p.onUpgradeBlueprint?.()}>cp-upgrade-blueprint</button>
      <button onClick={() => p.onOpenPlaybook?.("pb-7")}>cp-open-pb7</button>
      <button onClick={() => p.onSwitchThesis?.("t-2")}>cp-switch-t2</button>
    </div>
  ),
}));
// The Settings page: its header, the active tab, and one button per registry tab calling onSelectTab (the page's
// own suite, settings/__tests__, renders the real tabs).
vi.mock("../settings/SettingsPage", () => ({
  SettingsPage: (p: any) => (
    <div>
      {p.header}
      <h1>SETTINGS</h1>
      <span data-testid="settings-tab">{p.tab}</span>
      <button onClick={() => p.onSelectTab("profile")}>pick-profile</button>
      <button onClick={() => p.onSelectTab("notifications")}>pick-notifications</button>
    </div>
  ),
}));
/* eslint-enable @typescript-eslint/no-explicit-any */

// Back, as the browser's button would: one step back in the router's history
function GoBack() {
  const navigate = useNavigate();
  return <button onClick={() => navigate(-1)}>browser-back</button>;
}

// prints the router's location, so a navigation is asserted on the URL itself
function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

function renderAt(url: string) {
  return render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter initialEntries={[url]}>
        <App />
        <Where />
        <GoBack />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const where = () => screen.getByTestId("where").textContent;
const homeTab = () => screen.getByText("Home");
const dashboardsMenu = () => screen.getByRole("button", { name: "Dashboards" });

beforeEach(() => {
  h.theses = { isLoading: false, error: null, data: [{ id: "t-1", name: "Thesis One" }] };
  h.clock = { isPending: false, data: SERVER_CLOCK };
  h.me = { isPending: false, data: STEWARD };
  h.buildStudio = {
    isLoading: false,
    isError: false,
    data: {
      thesis: {
        id: "t-1",
        name: "Thesis One",
        narrative: "Nuclear power demand.",
        basket: [],
      },
      candidates: [
        { id: "c-1", state: "voting", ticker: "CCJ", instrument_kind: "equity", segments: ["Fuel"] },
        { id: "c-2", state: "silent", ticker: "URA", instrument_kind: "etf", segments: ["ETFs"] },
      ],
      terms: [{ term: "HALEU" }, { term: "uranium" }],
    },
  };
  h.dashboards.length = 0;
  h.dashboards.push(BOARD);
  h.home = REAL.HOME_DASHBOARD;
});

describe("App routes — path → page", () => {
  it("/ renders the Board", async () => {
    renderAt("/");
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
  });

  it("/scoreboard renders the Scoreboard", () => {
    renderAt("/scoreboard");
    expect(screen.getByText("SCOREBOARD")).toBeInTheDocument();
  });

  it("/workbench redirects to /dashboards/cockpit?tab=build preserving ?asof=", async () => {
    h.dashboards.push(COCKPIT_DASH);
    renderAt("/workbench?asof=2026-06-01");
    expect(await screen.findByText("COCKPIT")).toBeInTheDocument();
    expect(where()).toBe("/dashboards/cockpit?asof=2026-06-01&tab=build");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
  });

  it("/playbooks and /playbooks/:playbookId render PlaybooksPage with nav callbacks", async () => {
    const user = userEvent.setup();
    renderAt("/playbooks?asof=2026-06-01");
    expect(screen.getByText("PLAYBOOKS")).toBeInTheDocument();
    expect(screen.getByTestId("pb-id").textContent).toBe("");
    expect(screen.getByTestId("pb-asof")).toHaveTextContent("2026-06-01");
    expect(screen.getByText("Playbooks")).toHaveClass("on");

    await user.click(screen.getByText("pb-open-42"));
    expect(where()).toBe("/playbooks/pb-42?asof=2026-06-01");
    expect(screen.getByTestId("pb-id")).toHaveTextContent("pb-42");

    await user.click(screen.getByText("pb-open-build"));
    expect(where()).toBe("/thesis/t-9?asof=2026-06-01&tab=build");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
    expect(screen.getByText("Build")).toHaveClass("on");
  });

  it("/admin renders the Admin", () => {
    renderAt("/admin");
    expect(screen.getByText("ADMIN")).toBeInTheDocument();
  });

  it("/admin/facts/:securityId renders the company page, never an Admin tab", () => {
    renderAt("/admin/facts/sec-42");
    expect(screen.getByText("COMPANY FACTS")).toBeInTheDocument();
    expect(screen.getByTestId("company-id")).toHaveTextContent("sec-42");
    expect(screen.queryByText("ADMIN")).toBeNull();
    expect(where()).toBe("/admin/facts/sec-42");
  });

  it("/radar renders the SPAC Radar", () => {
    renderAt("/radar");
    expect(screen.getByText("RADAR")).toBeInTheDocument();
  });

  it("/thesis/:thesisId renders the Cockpit with the id from the path", () => {
    renderAt("/thesis/t-42");
    expect(screen.getByText("COCKPIT")).toBeInTheDocument();
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-42");
  });

  it("an unknown path redirects Home (the Board)", async () => {
    renderAt("/no/such/place");
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(where()).toBe("/");
  });
});

describe("App routes — ?asof=", () => {
  it("reaches the page prop when well-formed", () => {
    renderAt("/scoreboard?asof=2026-06-01");
    expect(screen.getByTestId("sb-asof")).toHaveTextContent("2026-06-01");
  });

  it("falls back to the server's current night when malformed", async () => {
    renderAt("/?asof=junk");
    expect(await screen.findByTestId("board-asof")).toHaveTextContent("2026-10-26");
  });

  it("defaults to the server's current night when absent (F1), never the browser's date", async () => {
    renderAt("/");
    expect(await screen.findByTestId("board-asof")).toHaveTextContent("2026-10-26");
    expect(screen.queryByText("browser date")).toBeNull(); // the quiet note is the failure's only
  });

  it("holds every page until the server's clock settles, so nothing renders on a wrong date first", () => {
    h.clock = { isPending: true, data: undefined };
    renderAt("/");
    expect(screen.getByText("Loading…")).toBeInTheDocument();
    expect(screen.queryByTestId("board-asof")).toBeNull();
  });

  it("falls back to the browser's date with a quiet note when the server's clock fails", async () => {
    h.clock = { isPending: false, data: undefined };
    renderAt("/");
    expect(await screen.findByTestId("board-asof")).toHaveTextContent(todayISO());
    expect(screen.getByText("browser date")).toHaveAttribute("title", expect.stringMatching(/server's clock/));
  });

  it("is carried across a Board → Cockpit navigation", async () => {
    const user = userEvent.setup();
    renderAt("/?asof=2026-06-01");
    await user.click(await screen.findByText("board-select"));
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-9");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
  });

  it("is carried across Board → Scoreboard → Build → Playbooks tab moves", async () => {
    const user = userEvent.setup();
    h.dashboards.push(COCKPIT_DASH);
    renderAt("/?asof=2026-06-01");
    await user.click(screen.getByText("Scoreboard"));
    expect(screen.getByText("SCOREBOARD")).toBeInTheDocument();
    expect(screen.getByTestId("sb-asof")).toHaveTextContent("2026-06-01");
    await user.click(screen.getByText("Build"));
    expect(await screen.findByText("COCKPIT")).toBeInTheDocument();
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
    await user.click(screen.getByText("Playbooks"));
    expect(screen.getByText("PLAYBOOKS")).toBeInTheDocument();
    expect(screen.getByTestId("pb-asof")).toHaveTextContent("2026-06-01");
  });
});

describe("App routes — the Admin tab", () => {
  it("Home → Admin → Home round-trips with asof intact", async () => {
    const user = userEvent.setup();
    renderAt("/?asof=2026-06-01");
    await user.click(screen.getByText("Admin"));
    expect(screen.getByText("ADMIN")).toBeInTheDocument();
    await user.click(homeTab());
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(screen.getByTestId("board-asof")).toHaveTextContent("2026-06-01");
  });

  it("Admin → Build keeps the asof param riding", async () => {
    const user = userEvent.setup();
    h.dashboards.push(COCKPIT_DASH);
    renderAt("/admin?asof=2026-06-01");
    await user.click(screen.getByText("Build"));
    expect(await screen.findByText("COCKPIT")).toBeInTheDocument();
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
  });

  it("Home → Radar → Home round-trips with asof intact", async () => {
    const user = userEvent.setup();
    renderAt("/?asof=2026-06-01");
    await user.click(screen.getByText("Radar"));
    expect(screen.getByText("RADAR")).toBeInTheDocument();
    await user.click(homeTab());
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(screen.getByTestId("board-asof")).toHaveTextContent("2026-06-01");
  });
});

describe("App routes — Back returns to the originating view", () => {
  it("Scoreboard → Cockpit → Back lands on the Scoreboard with asof intact", async () => {
    const user = userEvent.setup();
    renderAt("/scoreboard?asof=2026-06-01");
    await user.click(screen.getByText("sb-select"));
    expect(screen.getByText("COCKPIT")).toBeInTheDocument();
    await user.click(screen.getByText("cp-back"));
    expect(screen.getByText("SCOREBOARD")).toBeInTheDocument();
    expect(screen.getByTestId("sb-asof")).toHaveTextContent("2026-06-01");
  });

  it("a fresh-tab Cockpit deep link (no state) Backs to Home, `/`", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/t-42?asof=2026-06-01");
    await user.click(screen.getByText("cp-back"));
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(where()).toBe("/?asof=2026-06-01");
    expect(screen.getByTestId("board-asof")).toHaveTextContent("2026-06-01");
  });
});

describe("App routes — the ?name= deep link", () => {
  it("a scoreboard row click lands the Cockpit with the name key AND asof carried", async () => {
    const user = userEvent.setup();
    renderAt("/scoreboard?asof=2026-06-01");
    await user.click(screen.getByText("sb-select"));
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-9");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("HIMS");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
  });

  it("?name= in a direct URL (the shared link) reaches the Cockpit prop", () => {
    renderAt("/thesis/t-42?name=OKLO");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("OKLO");
  });

  it("picking another name swaps the key; onSelectName(null) clears it", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/t-42?name=OKLO");
    await user.click(screen.getByText("cp-pick-xe"));
    expect(screen.getByTestId("cp-name")).toHaveTextContent("XE");
    await user.click(screen.getByText("cp-clear-name"));
    expect(screen.getByTestId("cp-name").textContent).toBe("");
  });

  it("a name-less select (a thesis-level span) opens the bare Cockpit", async () => {
    const user = userEvent.setup();
    renderAt("/scoreboard");
    await user.click(screen.getByText("sb-select-bare"));
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-9");
    expect(screen.getByTestId("cp-name").textContent).toBe("");
  });

  it("Back from a name-deep-linked Cockpit returns to the Scoreboard", async () => {
    const user = userEvent.setup();
    renderAt("/scoreboard?asof=2026-06-01");
    await user.click(screen.getByText("sb-select"));
    await user.click(screen.getByText("cp-back"));
    expect(screen.getByText("SCOREBOARD")).toBeInTheDocument();
    expect(screen.getByTestId("sb-asof")).toHaveTextContent("2026-06-01");
  });
});

describe("App routes — the ?rail= dial", () => {
  it("defaults to open — an ordinary Cockpit URL carries no rail param", () => {
    renderAt("/thesis/t-42");
    expect(screen.getByTestId("cp-rail")).toHaveTextContent("true");
  });

  it("?rail=0 in a direct URL (a reload, a shared link) reaches the prop collapsed", () => {
    renderAt("/thesis/t-42?rail=0");
    expect(screen.getByTestId("cp-rail")).toHaveTextContent("false");
  });

  it("only the exact \"0\" collapses — junk reads as open, never hiding the call", () => {
    renderAt("/thesis/t-42?rail=nope");
    expect(screen.getByTestId("cp-rail")).toHaveTextContent("true");
  });

  it("collapsing round-trips through the URL and reopening drops the param", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/t-42?asof=2026-06-01&name=OKLO");
    await user.click(screen.getByText("cp-rail-close"));
    expect(screen.getByTestId("cp-rail")).toHaveTextContent("false");
    // the dial rides ALONGSIDE the other params, never replacing them
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("OKLO");

    await user.click(screen.getByText("cp-rail-open"));
    expect(screen.getByTestId("cp-rail")).toHaveTextContent("true");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("OKLO");
  });
});

describe("App routes — the Scoreboard's ?edition= dial (editions S4)", () => {
  it("absent = null: the server's default edition (the param is not invented)", () => {
    renderAt("/scoreboard?asof=2026-06-01");
    expect(screen.getByTestId("sb-edition")).toHaveTextContent("null");
  });

  it("?edition=1 in a direct URL (a reload, a shared link) reaches the prop; junk reads as the default", () => {
    renderAt("/scoreboard?edition=1");
    expect(screen.getByTestId("sb-edition")).toHaveTextContent("1");
  });

  it("junk in ?edition= never reaches the page", () => {
    renderAt("/scoreboard?edition=latest");
    expect(screen.getByTestId("sb-edition")).toHaveTextContent("null");
  });

  it("picking an edition writes ?edition= beside the as-of, and Edition 0 is a real, named value", async () => {
    const user = userEvent.setup();
    renderAt("/scoreboard?asof=2026-06-01");
    await user.click(screen.getByText("sb-pick-edition-1"));
    expect(screen.getByTestId("sb-edition")).toHaveTextContent("1");
    expect(screen.getByTestId("sb-asof")).toHaveTextContent("2026-06-01"); // the dial rides alongside
    await user.click(screen.getByText("sb-pick-edition-0"));
    expect(screen.getByTestId("sb-edition")).toHaveTextContent("0");
  });
});

describe("App routes — the Dashboards (docs/DASHBOARDS.md)", () => {
  it("/dashboards renders the index's empty state while the registry is empty", () => {
    h.dashboards.length = 0;
    renderAt("/dashboards");
    expect(screen.getByText("No dashboards yet.")).toBeInTheDocument();
  });

  it("an unknown slug redirects to /dashboards", () => {
    renderAt("/dashboards/no-such-dashboard");
    expect(where()).toBe("/dashboards");
    expect(screen.getByRole("heading", { name: "Dashboards" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Board/ })).toHaveAttribute("href", "/dashboards/board");
  });

  it("the unknown-slug redirect keeps ?asof= (the index's links carry it)", () => {
    h.dashboards.push(FAKE);
    renderAt("/dashboards/no-such-dashboard?asof=2026-06-01");
    expect(screen.getByRole("link", { name: /Fake Dash/ })).toHaveAttribute(
      "href",
      "/dashboards/fake-dash?asof=2026-06-01",
    );
  });

  it("the index lists every registry entry (label, status, description), linking with ?asof= carried", () => {
    h.dashboards.push(FAKE);
    renderAt("/dashboards?asof=2026-06-01");
    const link = screen.getByRole("link", { name: /Fake Dash/ });
    expect(link).toHaveAttribute("href", "/dashboards/fake-dash?asof=2026-06-01");
    expect(link).toHaveTextContent("experimental");
    expect(link).toHaveTextContent("One fake dashboard for the route tests.");
    expect(screen.queryByText("No dashboards yet.")).not.toBeInTheDocument();
  });

  it("the index tile shows the entry's thumbnail on top: a decorative, lazy 320 x 200 image", () => {
    h.dashboards.push(FAKE);
    renderAt("/dashboards");
    const link = screen.getByRole("link", { name: /Fake Dash/ });
    const img = link.querySelector("img");
    expect(img).not.toBeNull();
    expect(img).toHaveAttribute("src", "/assets/fake-thumbnail.svg");
    expect(img).toHaveAttribute("alt", "");
    expect(img).toHaveAttribute("width", "320");
    expect(img).toHaveAttribute("height", "200");
    expect(img).toHaveAttribute("loading", "lazy");
    expect(img).toHaveAttribute("decoding", "async");
    // the frame comes first in the tile, then the label row
    expect(link.firstElementChild).toHaveClass("dash-tile-thumb");
    expect(link.children[1]).toHaveClass("dash-tile-head");
  });

  it("/dashboards/<slug> renders the entry's body inside the shell, with the as-of dial for an as-of view", async () => {
    h.dashboards.push(FAKE);
    renderAt("/dashboards/fake-dash?asof=2026-06-01");
    expect(await screen.findByText("FAKE BODY")).toBeInTheDocument();
    expect(screen.getByTestId("dash-asof")).toHaveTextContent("2026-06-01");
    expect(screen.getByRole("heading", { name: "Fake Dash" })).toBeInTheDocument();
    expect(screen.getByText("One fake dashboard for the route tests.")).toBeInTheDocument();
    expect(screen.getByLabelText("as-of")).toHaveValue("2026-06-01");
    expect(screen.getByRole("button", { name: "Dashboards" })).toHaveClass("on");
  });

  it("a now dashboard (asofAware false) shows no dial and its body reads today, whatever ?asof= says", async () => {
    h.dashboards.push(FAKE_NOW);
    renderAt("/dashboards/fake-now?asof=2026-06-01");
    expect(await screen.findByText("FAKE BODY")).toBeInTheDocument();
    expect(screen.getByTestId("dash-asof")).toHaveTextContent("2026-10-27"); // the server's today (F1)
    expect(screen.queryByLabelText("as-of")).not.toBeInTheDocument();
  });

  it("a company click opens the overlay drawer, Open in Cockpit navigates (asof + name carried), and Back returns to the dashboard", async () => {
    const user = userEvent.setup();
    h.dashboards.push(FAKE);
    renderAt("/dashboards/fake-dash?asof=2026-06-01");
    await user.click(await screen.findByText("dash-select"));
    // Company click keeps the user on the dashboard with the modal drawer open
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(screen.getByText("FAKE BODY")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Open in Cockpit/i }));
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-9");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("HIMS");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
    await user.click(screen.getByText("cp-back"));
    expect(await screen.findByText("FAKE BODY")).toBeInTheDocument();
    expect(screen.getByTestId("dash-asof")).toHaveTextContent("2026-06-01");
  });

  it("the top nav's menu reaches a dashboard from the Board with ?asof= carried", async () => {
    const user = userEvent.setup();
    h.dashboards.push(FAKE);
    renderAt("/?asof=2026-06-01");
    await user.click(screen.getByRole("button", { name: "Dashboards" }));
    await user.click(screen.getByRole("menuitem", { name: /Fake Dash/ }));
    expect(await screen.findByText("FAKE BODY")).toBeInTheDocument();
    expect(screen.getByTestId("dash-asof")).toHaveTextContent("2026-06-01");
  });
});

describe("App routes — the Board as the home dashboard", () => {
  it("the real registry: the Board is the first entry, core, as-of aware, fill, and the home slug", () => {
    expect(REAL.DASHBOARDS[0]).toBe(BOARD);
    expect(BOARD).toMatchObject({
      slug: "board",
      order: 0,
      label: "Board",
      description: "Every card in its lifecycle column, with the Decision Queue.",
      status: "core",
      asofAware: true,
      layout: "fill",
    });
    expect(REAL.HOME_DASHBOARD).toBe("board");
  });

  it("/ renders the Board through the shell in place: no redirect, no title row, Home lit, the dial on", async () => {
    const { container } = renderAt("/?asof=2026-06-01");
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(where()).toBe("/?asof=2026-06-01");
    expect(container.querySelector(".dash-shell")).toHaveClass("fill");
    expect(container.querySelector(".dash-title")).toBeNull();
    expect(screen.queryByRole("heading", { name: "Board" })).not.toBeInTheDocument();
    expect(homeTab()).toHaveClass("on");
    expect(dashboardsMenu()).not.toHaveClass("on");
    expect(screen.getByLabelText("as-of")).toHaveValue("2026-06-01");
    expect(screen.getByTestId("board-asof")).toHaveTextContent("2026-06-01");
    // one top bar: the shell's; the Board is handed no header of its own
    expect(screen.getAllByRole("navigation")).toHaveLength(1);
  });

  it("/dashboards/board renders the same Board, with the Dashboards menu lit instead of Home", async () => {
    const { container } = renderAt("/dashboards/board?asof=2026-06-01");
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(container.querySelector(".dash-title")).toBeNull();
    expect(dashboardsMenu()).toHaveClass("on");
    expect(homeTab()).not.toHaveClass("on");
    expect(screen.getByTestId("board-asof")).toHaveTextContent("2026-06-01");
  });

  it("the as-of dial at / rewrites ?asof= in place and the Board follows", async () => {
    renderAt("/?asof=2026-06-01");
    await screen.findByText("BOARD");
    fireEvent.change(screen.getByLabelText("as-of"), { target: { value: "2026-05-15" } });
    expect(where()).toBe("/?asof=2026-05-15");
    expect(screen.getByTestId("board-asof")).toHaveTextContent("2026-05-15");
  });

  it("a company click at / opens the CompanyDrawer overlay, Open in Cockpit carries ?name= and ?asof=, and Back returns to state.from", async () => {
    const user = userEvent.setup();
    renderAt("/?asof=2026-06-01");
    await user.click(await screen.findByText("board-select-name"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(where()).toBe("/?asof=2026-06-01");
    await user.click(screen.getByRole("button", { name: /Open in Cockpit/i }));
    expect(where()).toBe("/thesis/t-9?asof=2026-06-01&name=HIMS");
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-9");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("HIMS");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
    await user.click(screen.getByText("cp-back"));
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(where()).toBe("/?asof=2026-06-01");
  });

  it("a company click at /dashboards/board opens the CompanyDrawer overlay, and Open in Cockpit / Back returns to /dashboards/board", async () => {
    const user = userEvent.setup();
    renderAt("/dashboards/board?asof=2026-06-01");
    await user.click(await screen.findByText("board-select-name"));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Open in Cockpit/i }));
    expect(where()).toBe("/thesis/t-9?asof=2026-06-01&name=HIMS");
    await user.click(screen.getByText("cp-back"));
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(where()).toBe("/dashboards/board?asof=2026-06-01");
  });

  it("a column card (no name) opens the bare Cockpit, and with no ?asof= none is invented", async () => {
    const user = userEvent.setup();
    renderAt("/");
    await user.click(await screen.findByText("board-select"));
    expect(where()).toBe("/thesis/t-9");
    expect(screen.getByTestId("cp-name").textContent).toBe("");
    await user.click(screen.getByText("cp-back"));
    expect(where()).toBe("/");
  });

  it("with HOME_DASHBOARD pointed at another slug, / renders that dashboard (its own layout) with Home lit", async () => {
    h.home = "fake-dash";
    h.dashboards.push(FAKE);
    renderAt("/?asof=2026-06-01");
    expect(await screen.findByText("FAKE BODY")).toBeInTheDocument();
    expect(where()).toBe("/?asof=2026-06-01");
    expect(screen.queryByText("BOARD")).not.toBeInTheDocument();
    expect(screen.getByRole("heading", { name: "Fake Dash" })).toBeInTheDocument();
    expect(screen.getByTestId("dash-asof")).toHaveTextContent("2026-06-01");
    expect(homeTab()).toHaveClass("on");
    expect(dashboardsMenu()).not.toHaveClass("on");
  });

  it("a HOME_DASHBOARD the registry does not name lands on the index, as-of kept", () => {
    h.home = "no-such-dashboard";
    renderAt("/?asof=2026-06-01");
    expect(where()).toBe("/dashboards?asof=2026-06-01");
    expect(screen.getByRole("heading", { name: "Dashboards" })).toBeInTheDocument();
  });
});

describe("App routes — guards render on any URL", () => {
  it("loading", () => {
    h.theses = { isLoading: true, error: null, data: undefined };
    renderAt("/thesis/t-42?name=X");
    expect(screen.getByText("Loading…")).toBeInTheDocument();
  });

  it("API unreachable (the request failed)", () => {
    h.theses = { isLoading: false, error: new Error("boom"), data: undefined };
    renderAt("/scoreboard");
    expect(screen.getByText(/API not reachable/)).toBeInTheDocument();
  });

  it("a signed-in user with an EMPTY workspace gets the app, never the seed hint", async () => {
    h.theses = { isLoading: false, error: null, data: [] };
    renderAt("/");
    expect(await screen.findByText("BOARD")).toBeInTheDocument();
    expect(screen.queryByText(/API not reachable/)).toBeNull();
    expect(screen.queryByText(/pipeline\.seed/)).toBeNull();
  });

  it("an empty workspace reaches Build (BlueprintWizard), Playbooks, Scoreboard and Radar on their own URLs", async () => {
    h.theses = { isLoading: false, error: null, data: [] };
    h.dashboards.push(COCKPIT_DASH);
    for (const [url, text] of [
      ["/workbench", "BLUEPRINT WIZARD"],
      ["/playbooks", "PLAYBOOKS"],
      ["/scoreboard", "SCOREBOARD"],
      ["/radar", "RADAR"],
    ] as const) {
      const { unmount } = renderAt(url);
      expect(await screen.findByText(text)).toBeInTheDocument();
      unmount();
    }
  });
});

describe("App routes — /admin/:tab", () => {
  it("/admin renders the Overview with the URL made canonical", () => {
    renderAt("/admin");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("overview");
    expect(where()).toBe("/admin/overview");
  });

  it("/admin/insiders renders that tab", () => {
    renderAt("/admin/insiders");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("insiders");
    expect(where()).toBe("/admin/insiders");
  });

  it("an unknown tab lands on the Overview, keeping ?asof=", () => {
    renderAt("/admin/junk?asof=2026-06-01");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("overview");
    expect(where()).toBe("/admin/overview?asof=2026-06-01");
  });

  it("/admin/cash-burn renders the Cash & burn tab; /admin/facts-flags still opens Facts & flags", () => {
    const r = renderAt("/admin/cash-burn");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("cash-burn");
    expect(where()).toBe("/admin/cash-burn");
    r.unmount();
    renderAt("/admin/facts-flags?sc.page=2&company=sec-1&from=sc");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("facts-flags");
    expect(where()).toBe("/admin/facts-flags?sc.page=2&company=sec-1&from=sc");
  });

  it("an old Facts & flags link to the Cash and burn card opens the Cash & burn tab, its view and ?asof= kept", () => {
    const r = renderAt("/admin/facts-flags?cb.flag=ytd-raw&cb.page=2&asof=2026-06-01");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("cash-burn");
    expect(where()).toBe("/admin/cash-burn?cb.flag=ytd-raw&cb.page=2&asof=2026-06-01");
    r.unmount();
    renderAt("/admin/facts-flags?company=sec-1&from=cb");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("cash-burn");
    expect(where()).toBe("/admin/cash-burn?company=sec-1&from=cb");
  });

  it("an old link whose panel was opened from another card stays on Facts & flags, stale cb.* and all", () => {
    renderAt("/admin/facts-flags?cb.sort=ticker&company=sec-1&from=sc");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("facts-flags");
    expect(where()).toBe("/admin/facts-flags?cb.sort=ticker&company=sec-1&from=sc");
  });

  it("/admin/facts with no company is an unknown tab, not the company page", () => {
    renderAt("/admin/facts");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("overview");
    expect(where()).toBe("/admin/overview");
  });

  it("a tab click PUSHES (Back returns to the previous tab) and ?asof= rides", async () => {
    const user = userEvent.setup();
    renderAt("/admin/overview?asof=2026-06-01");
    await user.click(screen.getByText("pick-runs-backups"));
    expect(where()).toBe("/admin/runs-backups?asof=2026-06-01");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("runs-backups");
    await user.click(screen.getByText("browser-back"));
    expect(where()).toBe("/admin/overview?asof=2026-06-01");
    expect(screen.getByTestId("admin-tab")).toHaveTextContent("overview");
  });
});

describe("App routes — /settings/:tab", () => {
  it("/settings renders the Profile tab with the URL made canonical", () => {
    renderAt("/settings");
    expect(screen.getByText("SETTINGS")).toBeInTheDocument();
    expect(screen.getByTestId("settings-tab")).toHaveTextContent("profile");
    expect(where()).toBe("/settings/profile");
  });

  it("/settings/notifications renders that tab", () => {
    renderAt("/settings/notifications");
    expect(screen.getByTestId("settings-tab")).toHaveTextContent("notifications");
    expect(where()).toBe("/settings/notifications");
  });

  it("an unknown tab lands on Profile", () => {
    renderAt("/settings/junk");
    expect(screen.getByTestId("settings-tab")).toHaveTextContent("profile");
    expect(where()).toBe("/settings/profile");
  });

  it("the old /account redirects to /settings/profile", () => {
    renderAt("/account");
    expect(screen.getByTestId("settings-tab")).toHaveTextContent("profile");
    expect(where()).toBe("/settings/profile");
  });

  it("a tab click PUSHES (Back returns to the previous tab) and ?asof= rides", async () => {
    const user = userEvent.setup();
    renderAt("/settings/profile?asof=2026-06-01");
    await user.click(screen.getByText("pick-notifications"));
    expect(where()).toBe("/settings/notifications?asof=2026-06-01");
    expect(screen.getByTestId("settings-tab")).toHaveTextContent("notifications");
    await user.click(screen.getByText("browser-back"));
    expect(where()).toBe("/settings/profile?asof=2026-06-01");
    expect(screen.getByTestId("settings-tab")).toHaveTextContent("profile");
  });

  it("an unknown tab keeps ?asof= on the canonical URL", () => {
    renderAt("/settings/junk?asof=2026-06-01");
    expect(where()).toBe("/settings/profile?asof=2026-06-01");
  });

  it("the user menu's Settings link opens /settings/profile with ?asof= carried", async () => {
    const user = userEvent.setup();
    renderAt("/scoreboard?asof=2026-06-01");
    await user.click(screen.getByText("Settings"));
    expect(where()).toBe("/settings/profile?asof=2026-06-01");
    expect(screen.getByText("SETTINGS")).toBeInTheDocument();
  });
});

describe("App routes — the Cockpit as a core dashboard", () => {
  it("registers cockpit as a core fill-layout as-of-aware dashboard right after Board", () => {
    expect(COCKPIT_DASH).toMatchObject({
      slug: "cockpit",
      order: 5,
      label: "Cockpit",
      group: "daily",
      status: "core",
      asofAware: true,
      layout: "fill",
      openCompanyInCockpit: true,
    });
  });

  it("/dashboards/cockpit renders the first active thesis by default and switches via ?thesis= (keeping ?asof= and ?rail=0)", async () => {
    const user = userEvent.setup();
    h.theses = {
      isLoading: false,
      error: null,
      data: [
        { id: "t-1", name: "Thesis One" },
        { id: "t-2", name: "Thesis Two" },
      ],
    };
    h.dashboards.push(COCKPIT_DASH);
    renderAt("/dashboards/cockpit?asof=2026-06-01&name=HIMS&rail=0");
    expect(await screen.findByText("COCKPIT")).toBeInTheDocument();
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-1");
    expect(screen.getByTestId("cp-asof")).toHaveTextContent("2026-06-01");
    expect(screen.getByTestId("cp-name")).toHaveTextContent("HIMS");
    expect(screen.getByTestId("cp-rail")).toHaveTextContent("false");
    expect(screen.getByTestId("cp-embedded")).toHaveTextContent("true");

    await user.click(screen.getByText("cp-switch-t2"));
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-2");
    expect(screen.getByTestId("cp-name").textContent).toBe("");
    expect(where()).toBe("/dashboards/cockpit?asof=2026-06-01&rail=0&thesis=t-2");
  });

  it("/thesis/:thesisId switches thesis cleanly in place while preserving ?asof= and ?rail=0", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/t-1?asof=2026-06-01&name=HIMS&rail=0");
    await user.click(screen.getByText("cp-switch-t2"));
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-2");
    expect(screen.getByTestId("cp-name").textContent).toBe("");
    expect(where()).toBe("/thesis/t-2?asof=2026-06-01&rail=0");
  });

  it("/thesis/:thesisId preserves ?tab=build across thesis switches and navigates to /thesis/new on + New", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/t-1?asof=2026-06-01&tab=build");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
    expect(screen.getByText("Build")).toHaveClass("on");

    await user.click(screen.getByText("cp-switch-t2"));
    expect(where()).toBe("/thesis/t-2?asof=2026-06-01&tab=build");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");

    await user.click(screen.getByText("cp-new-thesis"));
    expect(where()).toBe("/thesis/new?asof=2026-06-01");
    expect(screen.getByTestId("blueprint-wizard")).toBeInTheDocument();
    expect(screen.getByTestId("bw-layout")).toHaveTextContent("page");
    expect(screen.getByTestId("bw-mode")).toHaveTextContent("create");

    await user.click(screen.getByText("bw-create-playbook"));
    expect(where()).toBe("/playbooks/pb-new?asof=2026-06-01");
  });

  it("/thesis/new renders full-page BlueprintWizard and navigates to the new card in Build mode on commit", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/new?asof=2026-06-01");
    expect(screen.getByTestId("blueprint-wizard")).toBeInTheDocument();
    expect(screen.getByTestId("bw-layout")).toHaveTextContent("page");
    expect(screen.getByTestId("bw-mode")).toHaveTextContent("create");
    expect(screen.getByText("Build")).toHaveClass("on");

    await user.click(screen.getByText("bw-create-card"));
    expect(where()).toBe("/thesis/t-new?asof=2026-06-01&tab=build");
    expect(screen.getByTestId("cp-thesis")).toHaveTextContent("t-new");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
  });

  it("/thesis/:thesisId/upgrade renders full-page BlueprintWizard prefilled from studio and returns to Build mode", async () => {
    const user = userEvent.setup();
    renderAt("/thesis/t-1?asof=2026-06-01&tab=build");
    await user.click(screen.getByText("cp-upgrade-blueprint"));
    expect(where()).toBe("/thesis/t-1/upgrade?asof=2026-06-01");
    expect(screen.getByTestId("blueprint-wizard")).toBeInTheDocument();
    expect(screen.getByTestId("bw-layout")).toHaveTextContent("page");
    expect(screen.getByTestId("bw-mode")).toHaveTextContent("upgrade");
    expect(screen.getByTestId("bw-existing")).toHaveTextContent("t-1");
    expect(screen.getByTestId("bw-name")).toHaveTextContent("Thesis One");
    expect(screen.getByTestId("bw-tickers")).toHaveTextContent("CCJ");
    expect(screen.getByTestId("bw-etfs")).toHaveTextContent("URA");
    expect(screen.getByTestId("bw-terms")).toHaveTextContent("HALEU,uranium");

    await user.click(screen.getByText("bw-create-card"));
    expect(where()).toBe("/thesis/t-new?asof=2026-06-01&tab=build");
  });

  it("legacy ?new=1 links redirect cleanly to /thesis/new preserving ?asof=", async () => {
    h.dashboards.push(COCKPIT_DASH);
    const { unmount } = renderAt("/thesis/t-1?asof=2026-06-01&new=1");
    expect(screen.getByTestId("blueprint-wizard")).toBeInTheDocument();
    expect(where()).toBe("/thesis/new?asof=2026-06-01");
    unmount();

    renderAt("/dashboards/cockpit?asof=2026-06-01&tab=build&new=1");
    expect(await screen.findByTestId("blueprint-wizard")).toBeInTheDocument();
    expect(where()).toBe("/thesis/new?asof=2026-06-01");
  });

  it("/dashboards/cockpit switches Build | Monitor tabs cleanly and keeps default Monitor URLs free of ?tab=", async () => {
    const user = userEvent.setup();
    h.dashboards.push(COCKPIT_DASH);
    renderAt("/dashboards/cockpit?asof=2026-06-01");
    expect(await screen.findByText("COCKPIT")).toBeInTheDocument();
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("monitor");

    await user.click(screen.getByText("cp-tab-build"));
    expect(where()).toBe("/dashboards/cockpit?asof=2026-06-01&tab=build");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("build");
    expect(screen.getByText("Build")).toHaveClass("on");

    await user.click(screen.getByText("cp-tab-monitor"));
    expect(where()).toBe("/dashboards/cockpit?asof=2026-06-01");
    expect(screen.getByTestId("cp-tab")).toHaveTextContent("monitor");
  });
});
