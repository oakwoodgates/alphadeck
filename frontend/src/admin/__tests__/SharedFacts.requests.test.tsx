import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { SharedFacts } from "../SharedFacts";

// The Cash & burn tab over the REAL hooks (TanStack Query) with the transport mocked: what goes over the wire. A sized
// queue read (sort=size or a size_group) is the expensive one (the server computes the section's market caps), so the
// small-group card makes ONE: its pills come from its own page read (the server's flag counts follow the size group,
// whatever the flag, sort, offset and page size), never from a second read of their own.
const h = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../../api/client", () => ({ api: { GET: h.get } }));

type Query = Record<string, unknown>;

const ID = (n: number) => `00000000-0000-4000-8000-${String(n).padStart(12, "0")}`;

const cashRow = (n: number) => ({
  security_id: ID(n),
  ticker: `T${n}`,
  name: `Company ${n}`,
  cards: 1,
  pen_only: false,
  waiting_since: "2026-11-12T00:00:00Z",
  shares: null,
  cash_burn: {
    state: "awaiting_steward",
    candidate: {
      id: ID(900 + n),
      security_id: ID(n),
      fact_type: "cash_burn",
      outcome: "flag",
      flags: ["ytd-raw"],
      passages_unreadable: 0,
      recorded_at: "2026-11-01T00:00:00Z",
      cash_usd: 54460036,
      quarterly_burn_usd: 32278872,
      event_date: "2026-09-30",
    },
    value: null,
  },
  open_flags: 0,
  cap_usd: 12_000_000,
  cap_tier: "nano",
});

const body = (q: Query) => {
  const group = q.size_group;
  const offset = Number(q.offset ?? 0);
  const limit = Number(q.limit ?? 50);
  const total = group === "small_caps" ? 120 : group === "rest" ? 0 : 120;
  const items = group === "small_caps" ? Array.from({ length: Math.min(limit, total - offset) }, (_, i) => cashRow(offset + i + 1)) : [];
  return {
    items,
    total,
    pen_only_total: 0,
    section_counts: { facts: 0, user_flags: 0, audit_findings: 0, cash_burn: 120, shares_outstanding: 0 },
    // with a size group the pills count that group (7 here); the whole queue's count is 9
    flag_counts: {
      cash_burn: [{ flag: "ytd-raw", count: group === "small_caps" ? 7 : 9 }],
      shares_outstanding: [],
    },
    size_counts: { small_caps: 120, rest: 0 },
  };
};

const queueCalls = (): Query[] =>
  h.get.mock.calls.filter((c) => c[0] === "/admin/platform-values/queue").map((c) => c[1].params.query as Query);

const sized = (q: Query) => q.sort === "size" || "size_group" in q;

function renderCash() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <MemoryRouter initialEntries={["/admin/cash-burn"]}>
        <SharedFacts scope="cash_burn" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  h.get.mockReset();
  h.get.mockImplementation(async (path: string, opts: { params: { query: Query } }) =>
    path === "/admin/platform-values/queue"
      ? { data: body(opts.params.query), error: undefined }
      : { data: undefined, error: { detail: "not in this test" } },
  );
});

describe("SharedFacts: the Cash & burn tab's sized reads", () => {
  it("the small-group card makes ONE sized request, and its pills count its own group from it", async () => {
    renderCash();
    const card = await screen.findByTestId("sf-section-cash-burn");
    await waitFor(() => expect(within(card).getAllByTestId("sf-row").length).toBeGreaterThan(0));
    expect(within(card).getByTestId("sf-pill-ytd-raw")).toHaveTextContent("7");
    const small = queueCalls().filter((q) => q.size_group === "small_caps");
    expect(small).toHaveLength(1);
    // the tab's head read (the section's totals, sorted by size) and the card's page: nothing else is sized
    expect(queueCalls().filter(sized)).toHaveLength(2);
  });

  it("a new page keeps the pills' counts while it loads, and still makes one request", async () => {
    renderCash();
    const card = await screen.findByTestId("sf-section-cash-burn");
    await waitFor(() => expect(within(card).getAllByTestId("sf-row").length).toBeGreaterThan(0));
    let release: (() => void) | undefined;
    const base = h.get.getMockImplementation()!;
    h.get.mockImplementation((path: string, opts: { params: { query: Query } }) =>
      path === "/admin/platform-values/queue" && Number(opts.params.query.offset ?? 0) > 0
        ? new Promise((resolve) => {
            release = () => resolve(base(path, opts));
          })
        : base(path, opts),
    );
    await userEvent.setup().click(within(card).getByRole("button", { name: "Next page" }));
    await waitFor(() => expect(queueCalls().filter((q) => Number(q.offset) > 0)).toHaveLength(1));
    // loading: the previous page's counts stay
    expect(within(card).getByTestId("sf-pill-ytd-raw")).toHaveTextContent("7");
    release?.();
    await waitFor(() => expect(within(card).getByTestId("sf-range")).toHaveTextContent(/^26/));
    expect(within(card).getByTestId("sf-pill-ytd-raw")).toHaveTextContent("7");
    expect(queueCalls().filter((q) => q.size_group === "small_caps" && Number(q.offset) > 0)).toHaveLength(1);
  });
});
