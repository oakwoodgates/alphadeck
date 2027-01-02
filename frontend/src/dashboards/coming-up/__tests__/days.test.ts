import { afterEach, describe, expect, it } from "vitest";

import { addDays, addMonths, addMonthsTo, daysBetween, lastDay, mondayOf, say, weekdayOf } from "../days";

// Calendar arithmetic. Node reads process.env.TZ on each call, so the same checks run where the clocks change, and on
// both sides of UTC.

const home = process.env.TZ;
afterEach(() => {
  if (home === undefined) delete process.env.TZ;
  else process.env.TZ = home;
});

describe.each(["UTC", "America/New_York", "Europe/London", "Pacific/Auckland", "America/Sao_Paulo"])("days in %s", (tz) => {
  it("steps one day at a time over two years, clock changes and year ends included", () => {
    process.env.TZ = tz;
    let on = "2026-01-01";
    for (let i = 1; i <= 800; i++) {
      const next = addDays(on, 1);
      expect(daysBetween(on, next)).toBe(1);
      expect(weekdayOf(next)).toBe((weekdayOf(on) + 1) % 7);
      expect(next > on).toBe(true);
      on = next;
    }
    expect(on).toBe("2028-03-11");
    expect(daysBetween("2026-01-01", on)).toBe(800);
  });

  it("names the day it was given", () => {
    process.env.TZ = tz;
    expect(say("2027-03-14", { weekday: "short", month: "short", day: "numeric" })).toBe("Sun, Mar 14");
    expect(say("2027-01-01", { month: "long", year: "numeric" })).toBe("January 2027");
  });
});

describe("months", () => {
  it("steps over a year end", () => {
    expect(addMonths("2026-11", 2)).toBe("2027-01");
    expect(addMonths("2026-12", 1)).toBe("2027-01");
    expect(addMonths("2027-01", -1)).toBe("2026-12");
  });
  it("ends each month on its last day", () => {
    expect([lastDay("2027-02"), lastDay("2028-02"), lastDay("2026-12")]).toEqual(["2027-02-28", "2028-02-29", "2026-12-31"]);
  });
  it("keeps the day of the month, or the last one when the month is shorter", () => {
    expect(addMonthsTo("2026-10-31", 4)).toBe("2027-02-28");
    expect(addMonthsTo("2027-01-02", 12)).toBe("2028-01-02");
  });
  it("starts a week on Monday", () => {
    expect(mondayOf("2027-01-03")).toBe("2026-12-28");
    expect(mondayOf("2026-12-28")).toBe("2026-12-28");
  });
});
