import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import type { StaleCompanyOut } from "../../api/hooks";
import { useAdminOwed } from "../owed";
import { StaleCompanies } from "../StaleCompanies";

// The transport, mocked; the REAL hooks run. The Admin tabs' owed counts (useAdminOwed) read the Stale companies tab
// through the card's own hook and key, so the card and the badge share ONE cache entry and ONE request. Generic
// fixture: tickers ZZ1..ZZ3.
const h = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../../api/client", () => ({ api: { GET: h.get } }));

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const company = (n: number, kind: string): StaleCompanyOut =>
  ({
    security_id: ID(n),
    ticker: `ZZ${n}`,
    name: `Example ${n}`,
    cards: 1,
    pen_only: false,
    kind,
    shares: 12_000_000,
    shares_date: "2024-03-31",
    shares_source_ref: null,
    age_days: 700,
    limit_days: 548,
    no_count: false,
    withheld: false,
    cash_date: "2024-03-31",
    cash_age_days: 700,
    proposal: null,
    standing: null,
    history: [],
  }) as StaleCompanyOut;

const STALE = {
  to_decide: [company(1, "to_decide"), company(2, "to_decide")],
  decided: [company(3, "decided")],
  no_reason: [],
};

function StaleLine() {
  const q = useAdminOwed().queues.find((x) => x.key === "stale-companies");
  return <div data-testid="probe">{q?.count == null ? "unread" : `${q.count}: ${q.words}`}</div>;
}

beforeEach(() => {
  h.get.mockReset();
  h.get.mockImplementation(async (path: string) =>
    path === "/admin/stale-companies" ? { data: STALE, error: undefined } : { data: undefined, error: { detail: "n/a" } },
  );
});

describe("useAdminOwed: the queues", () => {
  it("are the nine owed queues: the Issues tab owes nothing and adds none", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    function Keys() {
      const { queues, byTab } = useAdminOwed();
      return (
        <div data-testid="keys">
          {queues.map((q) => q.key).join(",")}|{String(byTab.issues)}
        </div>
      );
    }
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <Keys />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() =>
      expect(screen.getByTestId("keys")).toHaveTextContent(
        "amendments,holds,price-repairs,company-list,splits,shared-facts,cash-burn,stale-companies,onboarding|null",
      ),
    );
    expect(h.get.mock.calls.filter((c) => c[0] === "/admin/issues")).toHaveLength(0);
  });
});

describe("useAdminOwed: the Stale companies count", () => {
  it("shares the card's one request, and counts To decide only", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    render(
      <QueryClientProvider client={qc}>
        <MemoryRouter>
          <StaleLine />
          <StaleCompanies />
        </MemoryRouter>
      </QueryClientProvider>,
    );
    await waitFor(() => expect(screen.getByTestId("probe")).toHaveTextContent("2: 2 companies to decide"));
    expect(screen.getByTestId("adm-stale-to-decide-head")).toHaveTextContent("To decide (2)");
    expect(h.get.mock.calls.filter((c) => c[0] === "/admin/stale-companies")).toHaveLength(1);
  });
});
