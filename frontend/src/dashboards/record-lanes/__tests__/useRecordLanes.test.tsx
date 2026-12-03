import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({ get: vi.fn(async () => ({ data: { theses: [] }, error: null })) }));
vi.mock("../../../api/client", () => ({ api: { GET: h.get } }));

import { useRecordLanes } from "../useRecordLanes";

function setup() {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
  return { qc, wrapper };
}

describe("useRecordLanes", () => {
  it("GETs /scoreboard at the as-of, archived included, with no edition", async () => {
    const { wrapper } = setup();
    const { result } = renderHook(() => useRecordLanes("2026-12-01"), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(h.get).toHaveBeenLastCalledWith("/scoreboard", { params: { query: { asof: "2026-12-01", include_archived: true } } });
  });

  it("keys under the scoreboard prefix, so the nightly invalidation refreshes it", async () => {
    const { qc, wrapper } = setup();
    const { result } = renderHook(() => useRecordLanes("2026-12-01"), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const key = qc.getQueryCache().getAll()[0].queryKey;
    expect(key[0]).toBe("scoreboard");
    const n = h.get.mock.calls.length;
    await qc.invalidateQueries({ queryKey: ["scoreboard"] });
    await waitFor(() => expect(h.get.mock.calls.length).toBeGreaterThan(n));
  });
});
