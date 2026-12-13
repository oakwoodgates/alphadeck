import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminUserOut, AdminUsersOut, AdminWorkspaceOut } from "../../api/hooks";
import { Users, scopeWords, totalsWords } from "../Users";

// The Admin "Users" tab over mocked hooks, typed against the generated wire shape (AdminUsersOut, the object
// GET /admin/users returns in backend/tests/app/test_admin_users.py). The gates: the rows render quietly and a
// disabled account is grayed, never hidden; every action asks first and only Confirm calls its route; the one-time
// password shows once and is gone after the tab is left; a server refusal shows the server's own sentence.

const S_ID = "00000000-0000-0000-0000-0000000000a1";
const P_ID = "00000000-0000-0000-0000-0000000000a2";
const OFF_ID = "00000000-0000-0000-0000-0000000000a3";
const W_S = "11111111-0000-0000-0000-0000000000b1";
const W_P = "22222222-0000-0000-0000-0000000000b2";

const user = (over: Partial<AdminUserOut>): AdminUserOut => ({
  id: P_ID,
  email: "pat@example.com",
  display_name: "Pat",
  role: "user",
  workspace_id: W_P,
  workspace_name: "Pat's workspace",
  created_at: "2026-10-01T14:00:00Z",
  disabled_at: null,
  last_seen_at: "2026-12-01T15:00:00Z",
  live_sessions: 1,
  live_tokens: 2,
  webhook_set: true,
  allowance_exempt: false,
  allowance_used: { extract: 2, price_pull: 0, holdings: 0, chain_draft: 0, term_run: 0, flag: 1 },
  ...over,
});

const workspace = (over: Partial<AdminWorkspaceOut>): AdminWorkspaceOut => ({
  id: W_P,
  name: "Pat's workspace",
  members: 1,
  cap_live_cards: 5,
  cap_companies: null,
  cap_terms_per_card: 40,
  live_cards: 2,
  companies: 31,
  max_terms_on_a_card: 12,
  onboarding_waiting: 3,
  ...over,
});

const STEWARD = user({
  id: S_ID,
  email: "steward@example.com",
  display_name: "Steward",
  role: "super_admin",
  workspace_id: W_S,
  workspace_name: "Steward's workspace",
  webhook_set: false,
  allowance_exempt: true,
  allowance_used: { extract: 0, price_pull: 0, holdings: 0, chain_draft: 0, term_run: 0, flag: 0 },
});
const PLAIN = user({});
const DISABLED = user({
  id: OFF_ID,
  email: "gone@example.com",
  display_name: "Gone",
  disabled_at: "2026-11-20T10:00:00Z",
  last_seen_at: null,
  live_sessions: 0,
  live_tokens: 0,
  webhook_set: false,
  allowance_used: { extract: 0, price_pull: 0, holdings: 0, chain_draft: 0, term_run: 0, flag: 0 },
});

const readout = (over: Partial<AdminUsersOut> = {}): AdminUsersOut => ({
  users: [STEWARD, PLAIN, DISABLED],
  workspaces: [
    workspace({
      id: W_S,
      name: "Steward's workspace",
      cap_live_cards: null,
      cap_terms_per_card: null,
      live_cards: 40,
      companies: 900,
      max_terms_on_a_card: 60,
    }),
    workspace({}),
  ],
  allowance_limits: { extract: 30, price_pull: 10, holdings: 30, chain_draft: 10, term_run: 20, flag: 0 },
  market_day: "2026-12-02",
  totals: {
    users: 3,
    users_enabled: 2,
    workspaces: 2,
    live_cards: 42,
    companies: 9100,
    calls: 123456,
    newest_backup_at: "2026-12-01T03:15:00Z",
  },
  ...over,
});

type Mut = {
  mutate: ReturnType<typeof vi.fn>;
  reset: ReturnType<typeof vi.fn>;
  isPending: boolean;
  isError: boolean;
  error: unknown;
};
const mut = (): Mut => ({ mutate: vi.fn(), reset: vi.fn(), isPending: false, isError: false, error: null });

const h = vi.hoisted(() => ({
  q: {} as Record<string, unknown>,
  me: {} as Record<string, unknown>,
  disabled: {} as Record<string, unknown>,
  role: {} as Record<string, unknown>,
  caps: {} as Record<string, unknown>,
  create: {} as Record<string, unknown>,
}));

vi.mock("../../api/hooks", () => ({
  useAdminUsers: () => h.q,
  useMe: () => h.me,
  useSetAdminUserDisabled: () => h.disabled,
  useSetAdminUserRole: () => h.role,
  useSetWorkspaceCaps: () => h.caps,
  useCreateAdminUser: () => h.create,
}));

const m = (x: Record<string, unknown>) => x as unknown as Mut;
const row = (email: string) =>
  screen.getAllByTestId("adm-users-row").find((r) => within(r).queryByText(email)) as HTMLElement;

describe("Users (the Admin Users tab)", () => {
  beforeEach(() => {
    h.q = { data: readout(), isError: false, error: null };
    h.me = { data: { id: S_ID } };
    h.disabled = mut();
    h.role = mut();
    h.caps = mut();
    h.create = mut();
  });

  it("renders every account and workspace quietly; a disabled account is grayed, never hidden", () => {
    render(<Users />);
    const rows = screen.getAllByTestId("adm-users-row");
    expect(rows).toHaveLength(3);
    expect(row("steward@example.com")).toHaveTextContent("(you)");
    expect(row("steward@example.com")).toHaveTextContent("steward");
    expect(row("steward@example.com")).toHaveTextContent("not counted");
    expect(row("pat@example.com")).toHaveTextContent("plain user");
    expect(row("pat@example.com")).toHaveTextContent("Pat's workspace");
    expect(row("pat@example.com")).toHaveTextContent("1 · 2");
    // a limit of 0 is no limit: the flag count carries no "of"
    expect(row("pat@example.com")).toHaveTextContent("2 of 30 extracts, 1 flags");
    expect(row("pat@example.com")).not.toHaveClass("adm-grayed");
    expect(row("gone@example.com")).toHaveClass("adm-grayed");
    expect(row("gone@example.com")).toHaveTextContent("disabled");
    expect(within(row("gone@example.com")).getByRole("button", { name: "Enable" })).toBeInTheDocument();

    const spaces = screen.getAllByTestId("adm-workspaces-row");
    expect(spaces).toHaveLength(2);
    expect(spaces[0]).toHaveTextContent("40 / no cap");
    expect(spaces[1]).toHaveTextContent("2 / 5");
    expect(spaces[1]).toHaveTextContent("31 / no cap");
    expect(spaces[1]).toHaveTextContent("12 / 40");

    // nothing loud, no password box, and nothing fired on mount
    expect(document.querySelector(".adm-loud")).toBeNull();
    expect(screen.queryByTestId("adm-users-password")).toBeNull();
    for (const x of [h.disabled, h.role, h.caps, h.create]) expect(m(x).mutate).not.toHaveBeenCalled();
  });

  it("shows the read's error, and nothing while it loads", () => {
    h.q = { data: undefined, isError: false, error: null };
    const { container, unmount } = render(<Users />);
    expect(container).toBeEmptyDOMElement();
    unmount();
    h.q = { data: undefined, isError: true, error: { detail: "only a steward signed in through the browser" } };
    render(<Users />);
    expect(screen.getByTestId("adm-users")).toHaveTextContent("only a steward signed in through the browser");
  });

  it("Disable asks first, names its way back, and only Confirm calls the route; Cancel calls nothing", async () => {
    const u = userEvent.setup();
    render(<Users />);
    await u.click(within(row("pat@example.com")).getByRole("button", { name: "Disable" }));
    const confirm = screen.getByTestId("adm-users-confirm");
    expect(confirm).toHaveTextContent("Disable pat@example.com?");
    expect(confirm).toHaveTextContent("Enable restores the account");
    expect(m(h.disabled).mutate).not.toHaveBeenCalled();

    await u.click(within(confirm).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByTestId("adm-users-confirm")).toBeNull();
    expect(m(h.disabled).mutate).not.toHaveBeenCalled();

    await u.click(within(row("pat@example.com")).getByRole("button", { name: "Disable" }));
    await u.click(within(screen.getByTestId("adm-users-confirm")).getByRole("button", { name: "Confirm" }));
    expect(m(h.disabled).mutate).toHaveBeenCalledTimes(1);
    expect(m(h.disabled).mutate.mock.calls[0][0]).toEqual({ userId: P_ID, disabled: true });
  });

  it("Enable is the inverse on a disabled account", async () => {
    const u = userEvent.setup();
    render(<Users />);
    await u.click(within(row("gone@example.com")).getByRole("button", { name: "Enable" }));
    expect(screen.getByTestId("adm-users-confirm")).toHaveTextContent("Disable is the way back");
    await u.click(within(screen.getByTestId("adm-users-confirm")).getByRole("button", { name: "Confirm" }));
    expect(m(h.disabled).mutate.mock.calls[0][0]).toEqual({ userId: OFF_ID, disabled: false });
  });

  it("a role change asks first and sends the other role, each way", async () => {
    const u = userEvent.setup();
    render(<Users />);
    await u.click(within(row("pat@example.com")).getByRole("button", { name: "Make steward" }));
    expect(screen.getByTestId("adm-users-confirm")).toHaveTextContent("Make pat@example.com a steward?");
    expect(m(h.role).mutate).not.toHaveBeenCalled();
    await u.click(within(screen.getByTestId("adm-users-confirm")).getByRole("button", { name: "Confirm" }));
    expect(m(h.role).mutate.mock.calls[0][0]).toEqual({ userId: P_ID, role: "super_admin" });

    await u.click(within(row("steward@example.com")).getByRole("button", { name: "Make plain user" }));
    await u.click(within(screen.getByTestId("adm-users-confirm")).getByRole("button", { name: "Confirm" }));
    expect(m(h.role).mutate.mock.calls[1][0]).toEqual({ userId: S_ID, role: "user" });
  });

  it("shows the server's own sentence when an account change is refused", () => {
    h.role = {
      ...mut(),
      isError: true,
      error: { detail: "this would leave no enabled super admin; promote another user first" },
    };
    render(<Users />);
    expect(screen.getByTestId("adm-users-error")).toHaveTextContent(
      "this would leave no enabled super admin; promote another user first",
    );
  });

  it("Edit caps sends only the filled fields after a confirm that names the old values", async () => {
    const u = userEvent.setup();
    render(<Users />);
    await u.click(within(screen.getAllByTestId("adm-workspaces-row")[1]).getByRole("button", { name: "Edit caps" }));
    const edit = screen.getByTestId("adm-caps-edit");
    expect(within(edit).getByRole("button", { name: "Review" })).toBeDisabled();
    await u.type(within(edit).getByLabelText("Companies"), "50");
    await u.type(within(edit).getByLabelText("Live cards"), "0");
    await u.click(within(edit).getByRole("button", { name: "Review" }));
    const confirm = screen.getByTestId("adm-caps-confirm");
    expect(confirm).toHaveTextContent("Set live cards to 0, companies to 50 for Pat's workspace?");
    expect(confirm).toHaveTextContent("It was: live cards 5, companies no cap, terms per card 40.");
    expect(m(h.caps).mutate).not.toHaveBeenCalled();
    await u.click(within(confirm).getByRole("button", { name: "Confirm" }));
    expect(m(h.caps).mutate.mock.calls[0][0]).toEqual({
      workspaceId: W_P,
      body: { live_cards: 0, companies: 50, clear: false },
    });
  });

  it("Remove all caps sends clear alone, after a confirm; a bad number cannot be reviewed", async () => {
    const u = userEvent.setup();
    render(<Users />);
    await u.click(within(screen.getAllByTestId("adm-workspaces-row")[1]).getByRole("button", { name: "Edit caps" }));
    const edit = screen.getByTestId("adm-caps-edit");
    await u.type(within(edit).getByLabelText("Companies"), "-3");
    expect(within(edit).getByRole("button", { name: "Review" })).toBeDisabled();
    expect(edit).toHaveTextContent("A cap is a whole number, 0 or more.");
    await u.click(within(edit).getByRole("button", { name: "Remove all caps" }));
    expect(screen.getByTestId("adm-caps-confirm")).toHaveTextContent("Remove all three caps of Pat's workspace?");
    expect(m(h.caps).mutate).not.toHaveBeenCalled();
    await u.click(within(screen.getByTestId("adm-caps-confirm")).getByRole("button", { name: "Confirm" }));
    expect(m(h.caps).mutate.mock.calls[0][0]).toEqual({ workspaceId: W_P, body: { clear: true } });
  });

  it("Create user: a confirm step, then the password shown once and gone after the tab is left", async () => {
    const u = userEvent.setup();
    m(h.create).mutate.mockImplementation((_vars: unknown, opts: { onSuccess: (out: unknown) => void }) =>
      opts.onSuccess({ user: user({ email: "ana@example.com" }), password: "s3cretGenerated20chr" }),
    );
    const first = render(<Users />);
    await u.click(screen.getByRole("button", { name: "Create user" }));
    const form = screen.getByTestId("adm-users-create");
    await u.type(within(form).getByLabelText("Email"), " ana@example.com ");
    await u.type(within(form).getByLabelText("Display name"), "Ana");
    await u.click(within(form).getByRole("button", { name: "Review" }));
    const confirm = screen.getByTestId("adm-users-create-confirm");
    expect(confirm).toHaveTextContent("Create ana@example.com as a plain user in a new workspace of their own?");
    expect(confirm).toHaveTextContent("Disable is the way back");
    expect(m(h.create).mutate).not.toHaveBeenCalled();

    await u.click(within(confirm).getByRole("button", { name: "Confirm" }));
    expect(m(h.create).mutate.mock.calls[0][0]).toEqual({
      email: "ana@example.com",
      display_name: "Ana",
      role: "user",
    });
    const box = screen.getByTestId("adm-users-password");
    expect(box).toHaveTextContent("ana@example.com");
    expect(box).toHaveTextContent("s3cretGenerated20chr");
    expect(box).toHaveTextContent("This password will not be shown again");
    expect(m(h.create).reset).toHaveBeenCalled(); // the mutation no longer holds the reply
    expect(screen.queryByTestId("adm-users-create")).toBeNull();

    // leaving the tab unmounts the panel; coming back shows no password
    first.unmount();
    render(<Users />);
    expect(screen.queryByTestId("adm-users-password")).toBeNull();
    expect(screen.queryByText("s3cretGenerated20chr")).toBeNull();
    expect(window.localStorage.length).toBe(0);
    expect(window.sessionStorage.length).toBe(0);
  });

  it("Create user offers no existing workspace, sends none, and shows a refusal's sentence", async () => {
    const u = userEvent.setup();
    const { rerender } = render(<Users />);
    await u.click(screen.getByRole("button", { name: "Create user" }));
    const form = screen.getByTestId("adm-users-create");
    await u.type(within(form).getByLabelText("Email"), "pat@example.com");
    await u.type(within(form).getByLabelText("Display name"), "Pat Two");
    await u.selectOptions(within(form).getByLabelText("Role"), "super_admin");
    expect(within(form).queryByLabelText("Workspace")).toBeNull();
    expect(within(form).queryByRole("option", { name: "Pat's workspace" })).toBeNull();
    expect(screen.getByTestId("adm-users-create-note")).toHaveTextContent(
      "A new user always gets a workspace of their own.",
    );
    await u.click(within(form).getByRole("button", { name: "Review" }));
    expect(screen.getByTestId("adm-users-create-confirm")).toHaveTextContent(
      "Create pat@example.com as a steward in a new workspace of their own?",
    );
    await u.click(within(screen.getByTestId("adm-users-create-confirm")).getByRole("button", { name: "Confirm" }));
    expect(m(h.create).mutate.mock.calls[0][0]).toEqual({
      email: "pat@example.com",
      display_name: "Pat Two",
      role: "super_admin",
    });

    h.create = { ...mut(), isError: true, error: { detail: "a user with email 'pat@example.com' already exists" } };
    rerender(<Users />);
    expect(screen.getByTestId("adm-users-create-error")).toHaveTextContent(
      "a user with email 'pat@example.com' already exists",
    );
    expect(screen.queryByTestId("adm-users-password")).toBeNull();
  });

  it("states the platform totals in one quiet line, and says so when no complete backup is on disk", () => {
    const { rerender } = render(<Users />);
    const line = screen.getByTestId("adm-users-totals");
    expect(line).toHaveClass("adm-quiet");
    expect(line).toHaveTextContent("3 users (2 enabled) · 2 workspaces · 42 live cards");
    expect(line).toHaveTextContent("9,100 companies in the security master · 123,456 rows in the calls log");
    expect(line).toHaveTextContent("newest complete backup");
    expect(document.querySelector(".adm-loud")).toBeNull();

    h.q = { data: readout({ totals: { ...readout().totals, newest_backup_at: null } }), isError: false, error: null };
    rerender(<Users />);
    expect(screen.getByTestId("adm-users-totals")).toHaveTextContent("no complete backup on disk");
    expect(totalsWords({ ...readout().totals, users: 1, users_enabled: 1, live_cards: 1 })).toContain(
      "1 user (1 enabled)",
    );
  });

  it("lists an account's live tokens and connected apps by name and scope, folded, in the Agents tab's words", () => {
    expect(scopeWords(null)).toBe("full access");
    expect(scopeWords(["read"])).toBe("read");
    expect(scopeWords(["read", "steward"])).toBe("read steward");
    h.q = {
      data: readout({
        users: [
          STEWARD,
          user({
            tokens: [
              { name: "laptop", scopes: ["read", "steward"], created_at: "2026-11-01T10:00:00Z", last_used_at: null },
              { name: "cli", scopes: null, created_at: "2026-11-02T10:00:00Z", last_used_at: "2026-12-01T10:00:00Z" },
            ],
            apps: [
              {
                client_name: "Desk app",
                client_known: false,
                scopes: ["read"],
                granted_at: "2026-11-10T10:00:00Z",
                last_used_at: null,
              },
            ],
          }),
        ],
      }),
      isError: false,
      error: null,
    };
    render(<Users />);
    const pat = row("pat@example.com");
    const fold = within(pat).getByTestId("adm-users-access");
    expect(fold).not.toHaveAttribute("open");
    expect(fold).toHaveTextContent("2 tokens · 1 connected app");
    const tokens = within(pat).getAllByTestId("adm-users-token");
    expect(tokens[0]).toHaveTextContent("laptop · read steward");
    expect(tokens[0]).toHaveTextContent("last used never");
    expect(tokens[1]).toHaveTextContent("cli · full access");
    expect(within(pat).getByTestId("adm-users-app")).toHaveTextContent("Desk app (self-registered) · read · granted");
    // an account that holds neither shows no fold (WB#3)
    expect(within(row("steward@example.com")).queryByTestId("adm-users-access")).toBeNull();
  });

  it("keeps today's use in the row and the earlier days behind a fold", () => {
    h.q = {
      data: readout({
        users: [
          user({
            allowance_history: [
              { market_day: "2026-12-01", used: { extract: 5, flag: 1 } },
              { market_day: "2026-11-30", used: { term_run: 2 } },
            ],
          }),
        ],
      }),
      isError: false,
      error: null,
    };
    render(<Users />);
    const pat = row("pat@example.com");
    expect(pat).toHaveTextContent("2 of 30 extracts, 1 flags");
    const fold = within(pat).getByTestId("adm-users-history");
    expect(fold).not.toHaveAttribute("open");
    expect(fold).toHaveTextContent("earlier days (2)");
    expect(fold).toHaveTextContent("2026-12-01: 5 extracts, 1 flags");
    expect(fold).toHaveTextContent("2026-11-30: 2 term runs");
  });

  it("shows each workspace's count of companies waiting in onboarding, quietly", () => {
    h.q = {
      data: readout({ workspaces: [workspace({ onboarding_waiting: 3 }), workspace({ id: W_S, onboarding_waiting: 0 })] }),
      isError: false,
      error: null,
    };
    render(<Users />);
    expect(screen.getByRole("columnheader", { name: "Waiting in onboarding" })).toBeInTheDocument();
    expect(screen.getAllByTestId("adm-workspaces-waiting").map((c) => c.textContent)).toEqual(["3", "0"]);
    expect(document.querySelector(".adm-loud")).toBeNull();
  });
});
