import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { App } from "../../App";
import { createQueryClient } from "../../api/queryClient";
import { SETTINGS_TABS } from "../registry";

// The Settings page (docs/AUTH.md §Settings page) in the REAL App, hooks and openapi-fetch client over a faked
// fetch (the auth.test.tsx harness): the tablist from the registry, the Profile save reaching the header, and
// the Notifications tab's write-only webhook field, status line, Remove and test message.

vi.hoisted(() => {
  const RealRequest = globalThis.Request;
  class PageRequest extends RealRequest {
    constructor(input: RequestInfo | URL, init?: RequestInit) {
      super(typeof input === "string" && input.startsWith("/") ? `http://localhost${input}` : input, init);
    }
  }
  globalThis.Request = PageRequest as typeof Request;
});

vi.mock("../../dashboards/DashboardShell", () => ({
  DashboardShell: () => <h1>HOME PAGE</h1>,
}));

const ME = {
  id: "u-2",
  email: "ana@example.test",
  display_name: "Ana Test",
  role: "user",
  workspace_id: "00000000-0000-0000-0000-0000000000a2",
};
const CLOCK = {
  current_night: "2026-10-26",
  action_day: "2026-10-27",
  market_today: "2026-10-27",
  market_tz: "America/New_York",
};
const EMAIL_PASSWORD_LABEL = "Current password, to change your sign-in email";
const TYPED_PASSWORD = "typed-in-a-test-only";
const STORED_URL = "https://hooks.slack.com/services/TEST/TEST/invented-for-tests";

type Reply = { status: number; body?: unknown };
let routes: Record<string, Reply | ((body: unknown) => Reply)>;
let calls: { key: string; body: unknown }[];

function json(r: Reply): Response {
  if (r.status === 204) return new Response(null, { status: 204 });
  return new Response(JSON.stringify(r.body ?? {}), {
    status: r.status,
    headers: { "Content-Type": "application/json" },
  });
}

beforeEach(() => {
  calls = [];
  routes = {
    "GET /auth/me": { status: 200, body: ME },
    "GET /theses": { status: 200, body: [] },
    "GET /clock": { status: 200, body: CLOCK },
    "GET /account/notifications/slack-webhook": { status: 200, body: { set: false, updated_at: null } },
  };
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: Request | string, init?: RequestInit) => {
      const req = input instanceof Request ? input : new Request(input, init);
      const path = new URL(req.url, "http://localhost").pathname.replace(/^\/api/, "");
      const key = `${req.method} ${path}`;
      const text = req.method === "GET" || req.method === "DELETE" ? "" : await req.text();
      const body = text ? JSON.parse(text) : undefined;
      calls.push({ key, body });
      const r = routes[key];
      if (!r) return json({ status: 404, body: { detail: `no fake for ${key}` } });
      return json(typeof r === "function" ? r(body) : r);
    }),
  );
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function Where() {
  const loc = useLocation();
  return <span data-testid="where">{loc.pathname + loc.search}</span>;
}

function renderAt(url: string, qc: QueryClient = createQueryClient()) {
  render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={[url]}>
        <App />
        <Where />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return qc;
}

const keys = () => calls.map((c) => c.key);

describe("the Settings page", () => {
  it("the tablist renders every registry entry, in registry order, with the active tab selected", async () => {
    renderAt("/settings/notifications");
    const tablist = await screen.findByRole("tablist", { name: "Settings" });
    const tabs = within(tablist).getAllByRole("tab");
    expect(tabs.map((t) => t.textContent)).toEqual(SETTINGS_TABS.map((t) => t.label));
    expect(SETTINGS_TABS.map((t) => t.slug)).toEqual(["profile", "notifications", "agents"]);
    expect(within(tablist).getByRole("tab", { name: "Notifications" })).toHaveAttribute("aria-selected", "true");
    expect(within(tablist).getByRole("tab", { name: "Profile" })).toHaveAttribute("aria-selected", "false");
  });
});

describe("the Profile tab", () => {
  it("is pre-filled, submits, and the header shows the new name at once", async () => {
    routes["PUT /account/profile"] = (body) => ({
      status: 200,
      body: { ...ME, ...(body as object) },
    });
    renderAt("/settings/profile");
    const name = (await screen.findByLabelText("Display name")) as HTMLInputElement;
    const email = screen.getByLabelText("Email") as HTMLInputElement;
    expect(name.value).toBe("Ana Test");
    expect(email.value).toBe("ana@example.test");
    const user = userEvent.setup();
    await user.clear(name);
    await user.type(name, "Ana Reyes");
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(document.querySelector(".user-name")).toHaveTextContent("Ana Reyes"));
    const put = calls.find((c) => c.key === "PUT /account/profile");
    expect(put?.body).toEqual({ display_name: "Ana Reyes", email: "ana@example.test" });
    expect(screen.queryByLabelText(EMAIL_PASSWORD_LABEL)).toBeNull(); // a name-only save asks for no password
    expect(keys().filter((k) => k === "GET /auth/me")).toHaveLength(1); // no refetch: the reply is the cache
  });

  it("shows the API's detail on a refused save", async () => {
    routes["PUT /account/profile"] = { status: 409, body: { detail: "that email is already in use" } };
    renderAt("/settings/profile");
    const email = (await screen.findByLabelText("Email")) as HTMLInputElement;
    const user = userEvent.setup();
    await user.clear(email);
    await user.type(email, "bo@example.test");
    await user.type(screen.getByLabelText(EMAIL_PASSWORD_LABEL), TYPED_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("that email is already in use");
    expect(document.querySelector(".user-name")).toHaveTextContent("Ana Test");
  });

  it("asks for the current password only while the email differs from the saved one, and sends it", async () => {
    routes["PUT /account/profile"] = (body) => {
      const { display_name, email } = body as { display_name: string; email: string };
      return { status: 200, body: { ...ME, display_name, email } };
    };
    renderAt("/settings/profile");
    const email = (await screen.findByLabelText("Email")) as HTMLInputElement;
    expect(screen.queryByLabelText(EMAIL_PASSWORD_LABEL)).toBeNull();
    const user = userEvent.setup();
    await user.clear(email);
    await user.type(email, "Ana@Example.test"); // a change of letter case is a change of the sign-in email
    expect(screen.getByLabelText(EMAIL_PASSWORD_LABEL)).toBeInTheDocument();
    await user.clear(email);
    await user.type(email, " ana@example.test "); // the saved one again (the server trims): the field goes away
    expect(screen.queryByLabelText(EMAIL_PASSWORD_LABEL)).toBeNull();
    await user.clear(email);
    await user.type(email, "ana.r@example.test");
    await user.type(screen.getByLabelText(EMAIL_PASSWORD_LABEL), TYPED_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByRole("status")).toHaveTextContent("Saved.");
    const put = calls.find((c) => c.key === "PUT /account/profile");
    expect(put?.body).toEqual({
      display_name: "Ana Test",
      email: "ana.r@example.test",
      current_password: TYPED_PASSWORD,
    });
    // saved: the new email is the saved one now, so the field is gone and holds nothing if it comes back
    await waitFor(() => expect(screen.queryByLabelText(EMAIL_PASSWORD_LABEL)).toBeNull());
    await user.type(email, "x");
    expect((screen.getByLabelText(EMAIL_PASSWORD_LABEL) as HTMLInputElement).value).toBe("");
  });

  it("shows a refused current password plainly and keeps what was typed", async () => {
    routes["PUT /account/profile"] = { status: 400, body: { detail: "the current password is wrong" } };
    renderAt("/settings/profile");
    const email = (await screen.findByLabelText("Email")) as HTMLInputElement;
    const user = userEvent.setup();
    await user.clear(email);
    await user.type(email, "ana.r@example.test");
    await user.type(screen.getByLabelText(EMAIL_PASSWORD_LABEL), "short");
    await user.click(screen.getByRole("button", { name: "Save" }));
    // too short to be any stored password: refused here, with no request
    expect(await screen.findByRole("alert")).toHaveTextContent("The current password is wrong.");
    expect(keys()).not.toContain("PUT /account/profile");
    await user.clear(screen.getByLabelText(EMAIL_PASSWORD_LABEL));
    await user.type(screen.getByLabelText(EMAIL_PASSWORD_LABEL), TYPED_PASSWORD);
    await user.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(keys()).toContain("PUT /account/profile"));
    expect(await screen.findByRole("alert")).toHaveTextContent("the current password is wrong");
    expect(email.value).toBe("ana.r@example.test");
    expect(document.querySelector(".user-name")).toHaveTextContent("Ana Test");
  });

  it("carries the change-password form below, which says what ends before it is submitted", async () => {
    renderAt("/settings/profile");
    const form = await screen.findByRole("form", { name: "Change password" });
    expect(form).toHaveTextContent("stops all your API tokens and disconnects all your connected apps");
    expect(form).toHaveTextContent("make new tokens and connect the apps again");
  });
});

describe("the Notifications tab", () => {
  it("unset: the logged-only status line, an empty field, no Remove and no test message", async () => {
    renderAt("/settings/notifications");
    expect(
      await screen.findByText("No Slack webhook. Armed calls and the nightly digest for your cards are logged only."),
    ).toBeInTheDocument();
    expect((screen.getByLabelText("Slack webhook URL") as HTMLInputElement).value).toBe("");
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Send a test message" })).toBeNull();
  });

  it("set: the field stays empty (the URL never comes back), Remove and the test message show", async () => {
    routes["GET /account/notifications/slack-webhook"] = {
      status: 200,
      body: { set: true, updated_at: "2026-11-07T12:00:00Z" },
    };
    routes["POST /account/notifications/slack-webhook/test"] = {
      status: 200,
      body: { delivered: true, detail: "Slack answered 200" },
    };
    renderAt("/settings/notifications");
    expect(await screen.findByText(/^Slack webhook set on /)).toBeInTheDocument();
    const input = screen.getByLabelText("Replace the Slack webhook URL") as HTMLInputElement;
    expect(input.value).toBe("");
    expect(input).toHaveAttribute("autocomplete", "off");
    expect(document.body.textContent).not.toContain("hooks.slack.com/services/TEST");
    await userEvent.setup().click(screen.getByRole("button", { name: "Send a test message" }));
    expect(await screen.findByText("Test message sent (Slack answered 200).")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Remove" })).toBeInTheDocument();
  });

  it("Save sends the URL, clears the field and re-reads the status; Remove clears it", async () => {
    let set = false;
    routes["GET /account/notifications/slack-webhook"] = () => ({
      status: 200,
      body: { set, updated_at: set ? "2026-11-07T12:00:00Z" : null },
    });
    routes["PUT /account/notifications/slack-webhook"] = () => {
      set = true;
      return { status: 204 };
    };
    routes["DELETE /account/notifications/slack-webhook"] = () => {
      set = false;
      return { status: 204 };
    };
    renderAt("/settings/notifications");
    const user = userEvent.setup();
    const input = (await screen.findByLabelText("Slack webhook URL")) as HTMLInputElement;
    await user.type(input, STORED_URL);
    await user.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText(/^Slack webhook set on /)).toBeInTheDocument();
    expect(calls.find((c) => c.key === "PUT /account/notifications/slack-webhook")?.body).toEqual({
      url: STORED_URL,
    });
    expect((screen.getByLabelText("Replace the Slack webhook URL") as HTMLInputElement).value).toBe("");
    await user.click(screen.getByRole("button", { name: "Remove" }));
    expect(
      await screen.findByText("No Slack webhook. Armed calls and the nightly digest for your cards are logged only."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
  });
});

describe("the last Slack delivery", () => {
  const SET = { set: true, updated_at: "2026-11-07T12:00:00Z" };
  const NOTHING = { last_attempt_at: null, last_kind: null, last_delivered: null, last_detail: null, last_success_at: null };
  const AT = "2026-12-10T03:30:00Z";
  const OK_AT = "2026-12-01T03:30:00Z";
  const day = (iso: string) => new Date(iso).toLocaleDateString();
  const status = (body: object) => {
    routes["GET /account/notifications/slack-webhook"] = { status: 200, body };
  };
  const mark = () => screen.queryByRole("img", { name: "last Slack message was not delivered" });
  const line = async () => (await screen.findByTestId("slack-delivery")).textContent;

  it("delivered: one plain line, no advice and no mark", async () => {
    status({ ...SET, ...NOTHING, last_attempt_at: AT, last_kind: "armed_call", last_delivered: true, last_detail: "http_200", last_success_at: AT });
    renderAt("/settings/notifications");
    expect(await line()).toBe(`Last message delivered on ${day(AT)} (an armed call).`);
    expect(screen.getByTestId("slack-delivery")).not.toHaveClass("login-error");
    expect(screen.queryByText(/next message will try again|no longer accepts/)).toBeNull();
    expect(mark()).toBeNull();
  });

  it("nothing sent yet: the muted line and no mark", async () => {
    status({ ...SET, ...NOTHING });
    renderAt("/settings/notifications");
    expect(await line()).toBe("No message has been sent to this webhook yet.");
    expect(screen.getByTestId("slack-delivery")).toHaveClass("muted");
    expect(mark()).toBeNull();
  });

  it("no webhook: no delivery line and no mark", async () => {
    status({ set: false, updated_at: null, ...NOTHING });
    renderAt("/settings/notifications");
    expect(
      await screen.findByText("No Slack webhook. Armed calls and the nightly digest for your cards are logged only."),
    ).toBeInTheDocument();
    expect(screen.queryByTestId("slack-delivery")).toBeNull();
    expect(mark()).toBeNull();
  });

  it("a gone webhook: the error line, the replace advice with the last arrival, and the error mark on the tab", async () => {
    status({ ...SET, last_attempt_at: AT, last_kind: "digest", last_delivered: false, last_detail: "http_404", last_success_at: OK_AT });
    renderAt("/settings/notifications");
    expect(await line()).toBe(`Last message not delivered on ${day(AT)}: Slack answered 404 (the nightly digest).`);
    expect(screen.getByTestId("slack-delivery")).toHaveClass("login-error");
    expect(
      screen.getByText(
        `Slack no longer accepts this webhook. Replace it, then send a test message. The last message that did arrive was on ${day(OK_AT)}.`,
      ),
    ).toHaveClass("muted");
    const tab = within(screen.getByRole("tablist", { name: "Settings" })).getByRole("tab", { name: /^Notifications/ });
    const m = within(tab).getByRole("img", { name: "last Slack message was not delivered" });
    expect(m).toHaveAttribute("title", "last Slack message was not delivered");
    expect(m.textContent).not.toMatch(/\d/); // an error mark, never a count
  });

  it("a transient failure: says Slack could not be reached and will try again, never to replace it", async () => {
    status({ ...SET, last_attempt_at: AT, last_kind: "test", last_delivered: false, last_detail: "timeout", last_success_at: null });
    renderAt("/settings/notifications");
    expect(await line()).toBe(`Last message not delivered on ${day(AT)}: Slack did not answer in time (a test message).`);
    expect(screen.getByText("Slack could not be reached. The next message will try again.")).toBeInTheDocument();
    expect(screen.queryByText(/Replace it|no longer accepts|did arrive/)).toBeNull(); // nothing ever arrived
    expect(mark()).not.toBeNull();
  });

  it("a 5xx or a 429: names the status and says the next message will try again", async () => {
    status({ ...SET, last_attempt_at: AT, last_kind: "armed_call", last_delivered: false, last_detail: "http_503", last_success_at: OK_AT });
    renderAt("/settings/notifications");
    expect(await line()).toBe(`Last message not delivered on ${day(AT)}: Slack answered 503 (an armed call).`);
    expect(
      screen.getByText(
        `Slack answered 503. The next message will try again. The last message that did arrive was on ${day(OK_AT)}.`,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/no longer accepts/)).toBeNull();
  });

  it("the mark shows on another tab too, and leaves once a test message is delivered", async () => {
    let delivered = false;
    routes["GET /account/notifications/slack-webhook"] = () => ({
      status: 200,
      body: delivered
        ? { ...SET, last_attempt_at: AT, last_kind: "test", last_delivered: true, last_detail: "http_200", last_success_at: AT }
        : { ...SET, last_attempt_at: AT, last_kind: "armed_call", last_delivered: false, last_detail: "http_410", last_success_at: null },
    });
    routes["POST /account/notifications/slack-webhook/test"] = () => {
      delivered = true;
      return { status: 200, body: { delivered: true, detail: "Slack answered 200" } };
    };
    renderAt("/settings/profile");
    expect(await screen.findByRole("img", { name: "last Slack message was not delivered" })).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("tab", { name: /^Notifications/ }));
    await user.click(await screen.findByRole("button", { name: "Send a test message" }));
    expect(await screen.findByText(`Last message delivered on ${day(AT)} (a test message).`)).toBeInTheDocument();
    await waitFor(() => expect(mark()).toBeNull());
  });
});
