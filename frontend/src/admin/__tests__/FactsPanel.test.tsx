import { fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation, useNavigationType } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { FactsPanel } from "../FactsPanel";

// The company editor in a side panel on Admin /admin/facts-flags: opened by ?company=, its header names the company,
// "Open full page" carries this view as the way back, ✕ and Escape close it (clearing ?company= and ?from=, replacing
// the entry), and an Escape in one of its fields first only leaves the field. The panel body is the company page's
// panel variant (its behavior is in CompanyFacts.test.tsx), stubbed here.

const h = vi.hoisted(() => ({
  company: undefined as Record<string, unknown> | undefined,
  bodies: [] as { securityId: string; variant?: string }[],
}));

vi.mock("../../api/hooks", () => ({
  useCompanyValues: (id: string | undefined) => ({
    data: id ? h.company : undefined,
    isLoading: false,
    isError: false,
    error: null,
  }),
}));

vi.mock("../CompanyFacts", () => ({
  CompanyFacts: (p: { securityId: string; variant?: string }) => {
    h.bodies.push(p);
    return (
      <div data-testid="cf-body" data-variant={p.variant}>
        {p.securityId}
        <input data-testid="fix-field" />
      </div>
    );
  },
}));

const SID = "00000000-0000-4000-8000-000000000007";

function Where() {
  const loc = useLocation();
  const nav = useNavigationType();
  return (
    <span data-testid="where" data-nav={nav}>
      {loc.pathname + loc.search}
    </span>
  );
}

const search = () => new URLSearchParams(screen.getByTestId("where").textContent?.split("?")[1] ?? "");

function mount(entry: string) {
  render(
    <MemoryRouter initialEntries={[entry]}>
      <FactsPanel asof={null} />
      <Where />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  h.company = { security_id: SID, ticker: "TKR", name: "Example Co" };
  h.bodies = [];
});

describe("FactsPanel", () => {
  it("renders nothing without ?company=", () => {
    mount("/admin/facts-flags?sc.page=2");
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(screen.queryByTestId("cf-body")).toBeNull();
  });

  it("opens on ?company= with the ticker and name in its header and the company page's panel variant inside", () => {
    mount(`/admin/facts-flags?sc.page=2&company=${SID}&from=sc`);
    const panel = screen.getByRole("complementary");
    expect(panel).toHaveTextContent("TKR");
    expect(panel).toHaveTextContent("Example Co");
    expect(screen.getByTestId("cf-body")).toHaveAttribute("data-variant", "panel");
    expect(h.bodies.at(-1)?.securityId).toBe(SID);
  });

  it("Open full page goes to the company page carrying this exact view as its way back", () => {
    const entry = `/admin/facts-flags?sc.page=2&company=${SID}&from=sc`;
    mount(entry);
    const href = screen.getByTestId("fp-full").getAttribute("href") ?? "";
    expect(href.split("?")[0]).toBe(`/admin/facts/${SID}`);
    expect(new URLSearchParams(href.split("?")[1]).get("back")).toBe(entry);
  });

  it("✕ closes it, clearing the selection and keeping the rest of the view, replacing the entry", async () => {
    mount(`/admin/facts-flags?sc.page=2&company=${SID}&from=sc`);
    await userEvent.setup().click(screen.getByRole("button", { name: "close drawer" }));
    expect(search().get("company")).toBeNull();
    expect(search().get("from")).toBeNull();
    expect(search().get("sc.page")).toBe("2");
    expect(screen.getByTestId("where")).toHaveAttribute("data-nav", "REPLACE");
    expect(screen.queryByRole("complementary")).toBeNull();
  });

  it("Escape in a field of the panel only leaves the field; a second Escape closes", () => {
    mount(`/admin/facts-flags?company=${SID}&from=sc`);
    const field = screen.getByTestId("fix-field");
    field.focus();
    fireEvent.keyDown(field, { key: "Escape" });
    expect(screen.getByRole("complementary")).toBeInTheDocument();
    expect(search().get("company")).toBe(SID);
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("complementary")).toBeNull();
    expect(search().get("company")).toBeNull();
  });

  it("a company the read does not know still opens a panel that closes (never a strand)", async () => {
    h.company = undefined;
    mount(`/admin/facts-flags?company=${SID}`);
    expect(screen.getByRole("complementary")).toHaveTextContent("Company");
    await userEvent.setup().click(screen.getByRole("button", { name: "close drawer" }));
    expect(search().get("company")).toBeNull();
  });
});
