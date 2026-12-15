import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { AdminIssueOut, AdminIssuesOut } from "../../api/hooks";
import { IssuesTab, fmtWhen, openIssueCount, whenWords } from "../IssuesTab";

// The Issues tab over a mocked read, typed against the generated wire shape (AdminIssuesOut, what GET /admin/issues
// returns in backend/tests/app/test_admin_issues_api.py). The gates: quiet when empty; each area under its own plain
// heading, never loud; links to the named tab; no card or thesis text even if a payload
// carried it; the read_error line; no button anywhere (read-only). Generic fixture names only.

const h = vi.hoisted(() => ({ q: {} as Record<string, unknown> }));
vi.mock("../../api/hooks", () => ({ useAdminIssues: () => h.q }));

const item = (over: Partial<AdminIssueOut> = {}): AdminIssueOut => ({
  area: "jobs",
  kind: "step_failed",
  label: "A scheduled job failed",
  subject: "warm_dashboards",
  detail: "exit 1 at 2026-12-13 03:30 UTC",
  since: "2026-12-13T03:30:00Z",
  last: "2026-12-13T03:30:00Z",
  count: 1,
  link: null,
  ...over,
});

const readout = (over: Partial<AdminIssuesOut> = {}): AdminIssuesOut => ({
  days: 7,
  open: [],
  recent: [],
  facts: [],
  read_error: false,
  ...over,
});

function renderTab() {
  return render(
    <MemoryRouter>
      <IssuesTab asof={null} />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  h.q = { data: readout(), isError: false, error: null };
});

describe("IssuesTab", () => {
  it("is quiet when nothing is open or recent", () => {
    renderTab();
    expect(screen.getByTestId("adm-issues-open")).toHaveTextContent("Nothing open.");
    expect(screen.getByTestId("adm-issues-recent")).toHaveTextContent("Nothing in the last 7 days.");
    expect(screen.queryByTestId("adm-issues-facts")).toBeNull();
    expect(screen.queryByTestId("adm-issues-read-error")).toBeNull();
    expect(document.querySelector(".adm-loud")).toBeNull();
    expect(screen.queryAllByRole("button")).toHaveLength(0);
  });

  it("groups each area under its plain heading, only areas with rows, never loud", () => {
    h.q = {
      data: readout({
        open: [
          item({ area: "values", kind: "change_stamp_failed", label: "A company's change stamp failed", subject: "ZZQA · CIK 0000000901" }),
          item({ area: "access", kind: "signin_failed", label: "Sign-in failed", subject: "u@example.test" }),
          item({ area: "notify", kind: "user_slack_failed", label: "A user's Slack delivery failed", subject: "u@example.test" }),
          item(),
          item({ area: "model", kind: "model_call_failed", label: "A model call failed", subject: "decompose" }),
          item({ area: "discovery", kind: "discovery_degraded", label: "Discovery degraded", subject: null }),
        ],
      }),
      isError: false,
      error: null,
    };
    renderTab();
    const headings: Record<string, string> = {
      values: "Stale or wrong values",
      access: "Sign-in and access",
      notify: "Notifications",
      jobs: "Nightly and scheduled jobs",
      model: "Model calls",
      discovery: "Discovery",
    };
    for (const [area, heading] of Object.entries(headings)) {
      const group = screen.getByTestId(`adm-issues-open-${area}`);
      const head = group.firstElementChild as HTMLElement;
      expect(head).toHaveTextContent(heading);
      expect(head.className).not.toContain("adm-loud");
    }
    expect(screen.getByTestId("adm-issues-open-values")).toHaveTextContent("ZZQA · CIK 0000000901");
    // recent is plain and quiet, even for values
    h.q = { data: readout({ recent: [item({ area: "values", kind: "change_stamp_failed" })] }), isError: false, error: null };
    renderTab();
    const recent = screen.getByTestId("adm-issues-recent-values");
    expect((recent.firstElementChild as HTMLElement).className).not.toContain("adm-loud");
    expect(screen.queryByTestId("adm-issues-recent-jobs")).toBeNull();
  });

  it("says when and how often, in UTC", () => {
    h.q = {
      data: readout({
        recent: [
          item({
            area: "notify",
            kind: "operator_slack_failed",
            label: "The operator's Slack post failed",
            subject: null,
            detail: "HTTP 404",
            since: "2026-12-12T01:00:00+00:00",
            last: "2026-12-13T09:15:00-05:00",
            count: 4,
          }),
        ],
      }),
      isError: false,
      error: null,
    };
    renderTab();
    const row = within(screen.getByTestId("adm-issues-recent-notify")).getByTestId("adm-issue-row");
    expect(row).toHaveTextContent(
      "The operator's Slack post failed · HTTP 404 · since 2026-12-12 01:00 UTC · last 2026-12-13 14:15 UTC · 4 times",
    );
    expect(whenWords({ since: null, last: null, count: 1 })).toBe("");
    expect(fmtWhen("not a time")).toBe("not a time");
  });

  it("lists sign-in and discovery events under their headings with the server's plain label", () => {
    // the labels are the backend registry's (db/ops_issue.py KINDS): the tab renders them as sent, so a new kind
    // needs no frontend map
    h.q = {
      data: readout({
        recent: [
          item({
            area: "access",
            kind: "signin_paused",
            label: "Sign-in paused after repeated failures",
            subject: "unknown address",
            detail: "sign-in from one network address paused after repeated failures",
            count: 3,
          }),
          item({
            area: "discovery",
            kind: "discovery_degraded",
            label: "A discovery run finished with gaps",
            subject: "u@example.test",
            detail: "3 of 10 search pages failed · tail sweep cut off",
          }),
        ],
      }),
      isError: false,
      error: null,
    };
    renderTab();
    expect(screen.getByTestId("adm-issues-recent-access")).toHaveTextContent(
      "Sign-in and accessSign-in paused after repeated failures · unknown address",
    );
    expect(screen.getByTestId("adm-issues-recent-discovery")).toHaveTextContent(
      "DiscoveryA discovery run finished with gaps · u@example.test · 3 of 10 search pages failed",
    );
    expect(screen.getByTestId("adm-issues-open")).toHaveTextContent("Nothing open.");
    expect(document.querySelector(".adm-loud")).toBeNull();
  });

  it("links to the named Admin tab and its card, and draws no link for an unknown tab", () => {
    h.q = {
      data: readout({
        open: [
          item({ kind: "cron_health", label: "Cron health: Nightly issues: 3 items", link: { tab: "overview", anchor: "adm-cron" } }),
          item({ area: "notify", kind: "user_slack_failed", label: "A user's Slack delivery failed", link: { tab: "users", anchor: null } }),
          item({ kind: "odd", label: "Odd", link: { tab: "nowhere", anchor: null } }),
        ],
      }),
      isError: false,
      error: null,
    };
    renderTab();
    const links = screen.getAllByTestId("adm-issue-link");
    // Nightly and scheduled jobs is listed before Notifications (AREA_HEADINGS)
    expect(links.map((a) => a.getAttribute("href"))).toEqual(["/admin/overview#adm-cron", "/admin/users"]);
    expect(links.map((a) => a.textContent)).toEqual(["open Overview", "open Users"]);
  });

  it("never shows card or thesis text, even when the payload carries stray fields", () => {
    const stray = {
      ...item(),
      thesis_name: "Private Card Delta",
      thesis_id: "7a1b2c3d-0000-4000-8000-000000000042",
      term: "secret discovery term",
    } as AdminIssueOut;
    h.q = {
      data: { ...readout({ open: [stray], recent: [stray] }), thesis_name: "Private Card Delta" } as AdminIssuesOut,
      isError: false,
      error: null,
    };
    const { container } = renderTab();
    for (const secret of ["Private Card Delta", "7a1b2c3d", "secret discovery term"]) {
      expect(container.textContent).not.toContain(secret);
    }
  });

  it("keeps the facts quiet and collapsed", () => {
    h.q = {
      data: readout({
        facts: [
          { kind: "backup_last", label: "Last backup", subject: "backup", at: "2026-12-13T03:30:00Z", detail: "last backup 2026-12-13 03:30 UTC" },
          { kind: "step_off", label: "A scheduled job is off", subject: "master_refresh", at: null, detail: "off as of 2026-10-01" },
        ],
      }),
      isError: false,
      error: null,
    };
    renderTab();
    const facts = screen.getByTestId("adm-issues-facts");
    expect(facts.tagName).toBe("DETAILS");
    expect(facts).not.toHaveAttribute("open");
    expect(facts).toHaveTextContent("Facts (2)");
    expect(facts).toHaveTextContent("off as of 2026-10-01");
    expect(facts.querySelector(".adm-loud")).toBeNull();
    expect(screen.getByTestId("adm-issues-open")).toHaveTextContent("Nothing open.");
  });

  it("says when part of the page could not be read", () => {
    h.q = { data: readout({ read_error: true }), isError: false, error: null };
    renderTab();
    expect(screen.getByTestId("adm-issues-read-error")).toHaveTextContent("Part of this page could not be read.");
  });

  it("shows loading, then the error when the read fails", () => {
    h.q = { data: undefined, isError: false, error: null };
    const { rerender } = renderTab();
    expect(screen.getByText("loading…")).toBeInTheDocument();
    h.q = { data: undefined, isError: true, error: { detail: "steward only" } };
    rerender(
      <MemoryRouter>
        <IssuesTab asof={null} />
      </MemoryRouter>,
    );
    expect(screen.getByText(/Issues unavailable: steward only/)).toBeInTheDocument();
  });

  it("counts what is open for the tab label, zero before the read", () => {
    expect(openIssueCount(undefined)).toBe(0);
    expect(openIssueCount(readout({ open: [item(), item()], recent: [item()] }))).toBe(2);
  });
});
