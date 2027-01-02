import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";

const h = vi.hoisted(() => ({ get: vi.fn() }));
vi.mock("../../../api/client", () => ({ api: { GET: h.get } }));

import { useComingUp } from "../useComingUp";
import { BUSY, TODAY } from "./ahead";

const wrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>{children}</QueryClientProvider>
);
const answer = (today: string) => h.get.mockResolvedValue({ data: { ...BUSY, today }, error: null });
const pass = (ms: number) => act(async () => void (await vi.advanceTimersByTimeAsync(ms)));
const MIN = 60_000;

beforeEach(() => {
  h.get.mockReset();
  vi.useFakeTimers();
  // 23:50 in New York on TODAY, already the next day in UTC
  vi.setSystemTime(new Date("2027-01-03T04:50:00Z"));
  answer(TODAY);
});
afterEach(() => vi.useRealTimers());

async function open() {
  const hook = renderHook(() => useComingUp(), { wrapper });
  await pass(0);
  return hook.result;
}

it("reads the dashboard's path once, with no date: catalysts keep no history", async () => {
  const result = await open();
  expect(result.current.data).toEqual(BUSY);
  await pass(5 * MIN);
  expect(h.get).toHaveBeenCalledTimes(1);
  expect(h.get.mock.calls[0][0]).toBe("/dashboards/coming-up");
  expect(JSON.stringify(h.get.mock.calls[0])).not.toContain("asof");
});

it("reads again once New York's day moves on, and then stays quiet", async () => {
  const result = await open();
  answer("2027-01-03");
  await pass(11 * MIN);
  expect(result.current.data?.today).toBe("2027-01-03");
  await pass(60 * MIN);
  expect(h.get).toHaveBeenCalledTimes(2);
});

it("asks again when the API's clock is still on the day before", async () => {
  const result = await open();
  await pass(11 * MIN);
  expect(h.get).toHaveBeenCalledTimes(2);
  expect(result.current.data?.today).toBe(TODAY);
  answer("2027-01-03");
  await pass(5 * MIN);
  expect(result.current.data?.today).toBe("2027-01-03");
  expect(h.get).toHaveBeenCalledTimes(3);
});

it("reads again as soon as a page that slept over midnight is seen", async () => {
  const result = await open();
  answer("2027-01-04");
  vi.setSystemTime(new Date("2027-01-04T15:00:00Z"));
  await act(async () => void document.dispatchEvent(new Event("visibilitychange")));
  await pass(0);
  expect(result.current.data?.today).toBe("2027-01-04");
});
