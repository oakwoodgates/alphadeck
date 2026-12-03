import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({ get: vi.fn(async () => ({ data: { theses: [] }, error: null })) }));
vi.mock("../../../api/client", () => ({ api: { GET: h.get } }));

import { useResultsWall } from "../useResultsWall";

describe("useResultsWall", () => {
  it("reads GET /scoreboard at the as-of with no edition, under the scoreboard key prefix", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
    const { result } = renderHook(() => useResultsWall("2026-07-24"), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    const call = h.get.mock.calls[0] as unknown as [string, { params: { query: Record<string, unknown> } }];
    expect(call[0]).toBe("/scoreboard");
    expect(call[1].params.query).toEqual({ asof: "2026-07-24", include_archived: true });
    expect(qc.getQueryCache().find({ queryKey: ["scoreboard", "results-wall", "2026-07-24"] })).toBeDefined();
  });
});
