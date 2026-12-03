import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({
  get: vi.fn(async () => ({ data: { theses: [] }, error: null })),
}));
vi.mock("../../../api/client", () => ({ api: { GET: h.get } }));

import { useYourCalls } from "../useYourCalls";

describe("useYourCalls", () => {
  it("GETs /scoreboard at the as-of with no edition switch, under the scoreboard key prefix", async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={qc}>{children}</QueryClientProvider>
    );
    const { result } = renderHook(() => useYourCalls("2026-11-20"), { wrapper });
    await waitFor(() => expect(result.current.isSuccess).toBe(true));
    expect(h.get).toHaveBeenLastCalledWith("/scoreboard", {
      params: { query: { asof: "2026-11-20", include_archived: true } },
    });
    expect(qc.getQueryCache().getAll()[0].queryKey[0]).toBe("scoreboard");
  });
});
