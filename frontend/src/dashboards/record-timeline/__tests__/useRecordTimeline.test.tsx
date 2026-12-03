import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";

import { useRecordTimeline } from "../useRecordTimeline";

const h = vi.hoisted(() => ({ GET: vi.fn() }));
vi.mock("../../../api/client", () => ({ api: { GET: h.GET } }));

describe("useRecordTimeline", () => {
  it("reads the Scoreboard at the as-of with archived cards and no edition, under the scoreboard key", async () => {
    h.GET.mockResolvedValue({ data: { theses: [] }, error: undefined });
    const qc = new QueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => <QueryClientProvider client={qc}>{children}</QueryClientProvider>;
    const { result } = renderHook(() => useRecordTimeline("2026-12-01"), { wrapper });
    await waitFor(() => expect(result.current.data).toBeDefined());
    expect(h.GET).toHaveBeenCalledWith("/scoreboard", { params: { query: { asof: "2026-12-01", include_archived: true } } });
    expect(qc.getQueryCache().getAll()[0].queryKey[0]).toBe("scoreboard");
  });
});
