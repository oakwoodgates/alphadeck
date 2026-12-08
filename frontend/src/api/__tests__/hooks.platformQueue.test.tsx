import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

// The transport, mocked; the REAL hooks run. The Shared facts head read and the Admin tab's owed counts
// (useAdminOwed) both call usePlatformQueue(0, "exclude") and must share ONE cache entry: the page size is the
// last argument, defaults to 50 and is part of the key, so a card's own size never splits that entry.
const h = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../client", () => ({ api: { GET: h.get } }));

import { usePlatformCoverage, usePlatformQueue } from "../hooks";

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={qc}>{children}</QueryClientProvider>
  );
  return { qc, wrapper };
}

beforeEach(() => {
  h.get.mockReset();
  h.get.mockResolvedValue({ data: { items: [], total: 0, pen_only_total: 0 }, error: undefined });
});

describe("usePlatformQueue page size", () => {
  it("the head read and the owed count share one entry; a card's size asks the server for that many", async () => {
    const { qc, wrapper } = setup();
    const head = renderHook(() => usePlatformQueue(0, "exclude"), { wrapper });
    const owed = renderHook(() => usePlatformQueue(0, "exclude"), { wrapper });
    await waitFor(() => expect(head.result.current.data).toBeDefined());
    await waitFor(() => expect(owed.result.current.data).toBeDefined());
    expect(h.get).toHaveBeenCalledTimes(1);
    expect(h.get.mock.calls[0][1].params.query).toMatchObject({ limit: 50, offset: 0, pen: "exclude", section: "all" });

    const card = renderHook(
      () => usePlatformQueue(25, "exclude", true, "shares_outstanding", null, "cards", "desc", 25),
      { wrapper },
    );
    await waitFor(() => expect(card.result.current.data).toBeDefined());
    expect(h.get).toHaveBeenCalledTimes(2);
    expect(h.get.mock.calls[1][1].params.query).toMatchObject({ limit: 25, offset: 25, section: "shares_outstanding" });
    expect(qc.getQueryCache().findAll({ queryKey: ["admin-platform-queue"] })).toHaveLength(2);
  });

  it("a size group rides the key and the query; the default sends none", async () => {
    const { qc, wrapper } = setup();
    const all = renderHook(() => usePlatformQueue(0, "exclude", true, "cash_burn", null, "size", null), { wrapper });
    const small = renderHook(
      () => usePlatformQueue(0, "exclude", true, "cash_burn", null, "size", null, 50, "small_caps"),
      { wrapper },
    );
    await waitFor(() => expect(all.result.current.data).toBeDefined());
    await waitFor(() => expect(small.result.current.data).toBeDefined());
    expect(h.get).toHaveBeenCalledTimes(2);
    const queries = h.get.mock.calls.map((c) => c[1].params.query);
    expect(queries.filter((q) => q.size_group === "small_caps")).toHaveLength(1);
    expect(queries.filter((q) => !("size_group" in q))).toHaveLength(1);
    expect(qc.getQueryCache().findAll({ queryKey: ["admin-platform-queue"] })).toHaveLength(2);
  });

  it("Fact coverage sends its page size", async () => {
    const { wrapper } = setup();
    const r = renderHook(() => usePlatformCoverage(100, null, "any", "cards", "desc", true, 100), { wrapper });
    await waitFor(() => expect(r.result.current.data).toBeDefined());
    expect(h.get.mock.calls[0][1].params.query).toMatchObject({ limit: 100, offset: 100 });
  });
});
