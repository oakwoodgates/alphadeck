import { describe, expect, it } from "vitest";

import { BACK, companyFactsPath, safeAdminBack } from "../../nav";
import {
  coverageViewEntries,
  lastPage,
  offsetOf,
  pageAt,
  queueViewEntries,
  readCoverageView,
  readPage,
  readQueueView,
  sortedQueueView,
  withEntries,
} from "../queueView";

// The URL view of each card on Admin /admin/facts-flags (queueView.ts): defaults are written by deleting the param,
// malformed values read as the defaults, the cards' prefixes never collide, and a company page's return address is
// only ever an Admin path.

const sp = (q: string) => new URLSearchParams(q);

describe("queue card views", () => {
  it("absent params read as the defaults: cards descending, no flag, page 1 of 25", () => {
    expect(readQueueView(sp(""), "sc", true)).toEqual({ sort: "cards", order: "desc", flag: null, page: 1, size: 25 });
  });

  it("malformed params read as the defaults", () => {
    const v = readQueueView(sp("sc.sort=bogus&sc.order=up&sc.flag=Bad%20Flag&sc.page=0&sc.size=30"), "sc", true);
    expect(v).toEqual({ sort: "cards", order: "desc", flag: null, page: 1, size: 25 });
    expect(readPage(sp("sc.page=-2"), "sc").page).toBe(1);
    expect(readPage(sp("sc.page=2.5"), "sc").page).toBe(1);
  });

  it("a card with no flag pills ignores a flag in the URL", () => {
    expect(readQueueView(sp("uf.flag=stale-cover"), "uf", false).flag).toBeNull();
    expect(readQueueView(sp("sc.flag=stale-cover"), "sc", true).flag).toBe("stale-cover");
  });

  it("each card reads only its own prefix", () => {
    const q = sp("sc.sort=ticker&sc.page=2&cb.page=4&cb.size=100&pen.sort=name");
    expect(readQueueView(q, "sc", true)).toMatchObject({ sort: "ticker", order: "asc", page: 2, size: 25 });
    expect(readQueueView(q, "cb", true)).toMatchObject({ sort: "cards", page: 4, size: 100 });
    expect(readQueueView(q, "uf", false)).toMatchObject({ sort: "cards", page: 1 });
    expect(readQueueView(q, "pen", false)).toMatchObject({ sort: "name", order: "asc" });
  });

  it("a card's own default sort: the Cash & burn cards read size ascending and write it by deleting the param", () => {
    expect(readQueueView(sp(""), "cb", true, "size")).toMatchObject({ sort: "size", order: "asc" });
    expect(readQueueView(sp("cbr.sort=size&cbr.order=desc"), "cbr", false, "size")).toMatchObject({
      sort: "size",
      order: "desc",
    });
    expect(readQueueView(sp("cb.sort=cards"), "cb", true, "size")).toMatchObject({ sort: "cards", order: "desc" });
    const prev = sp("cb.sort=ticker&cbr.open=1");
    const back = withEntries(prev, queueViewEntries("cb", readQueueView(sp(""), "cb", true, "size"), "size"));
    expect(back.toString()).toBe("cbr.open=1");
    const cards = withEntries(prev, queueViewEntries("cb", { sort: "cards", order: "desc", flag: null, page: 1, size: 25 }, "size"));
    expect(cards.get("cb.sort")).toBe("cards");
  });

  it("the Audit findings card keeps its own prefix, apart from User flags", () => {
    const q = sp("uf.page=2&af.page=3&af.sort=ticker&af.flag=stale-cover");
    expect(readQueueView(q, "af", false)).toMatchObject({ sort: "ticker", page: 3, flag: null });
    expect(readQueueView(q, "uf", false)).toMatchObject({ sort: "cards", page: 2 });
  });

  it("defaults are written by deleting the param, and other cards' params are kept", () => {
    const prev = sp("asof=2026-06-01&cb.page=3&sc.sort=ticker&sc.page=2");
    const back = withEntries(prev, queueViewEntries("sc", readQueueView(sp(""), "sc", true)));
    expect(back.toString()).toBe("asof=2026-06-01&cb.page=3");
    const set = withEntries(prev, queueViewEntries("sc", { sort: "waiting", order: "asc", flag: "x-y", page: 4, size: 50 }));
    expect(Object.fromEntries(set)).toEqual({
      asof: "2026-06-01",
      "cb.page": "3",
      "sc.sort": "waiting",
      "sc.order": "asc",
      "sc.flag": "x-y",
      "sc.page": "4",
      "sc.size": "50",
    });
  });

  it("a header click flips the same column, takes another's natural order, and goes to page 1", () => {
    const v = { sort: "cards" as const, order: "desc" as const, flag: null, page: 3, size: 50 };
    expect(sortedQueueView(v, "cards")).toMatchObject({ sort: "cards", order: "asc", page: 1, size: 50 });
    expect(sortedQueueView(v, "ticker")).toMatchObject({ sort: "ticker", order: "asc", page: 1 });
    expect(sortedQueueView(v, "waiting")).toMatchObject({ sort: "waiting", order: "desc", page: 1 });
  });

  it("page arithmetic: offsets, the page holding an offset, the last page with rows", () => {
    expect(offsetOf({ page: 3, size: 25 })).toBe(50);
    expect(pageAt(75, 50)).toBe(2);
    expect(pageAt(0, 100)).toBe(1);
    expect(lastPage(120, 25)).toBe(5);
    expect(lastPage(100, 25)).toBe(4);
    expect(lastPage(0, 25)).toBe(1);
  });
});

describe("Fact coverage view", () => {
  it("a filter needs both a known value and a known state", () => {
    expect(readCoverageView(sp("fc.value=cash_burn&fc.state=verified")).filter).toEqual({
      value: "cash_burn",
      state: "verified",
    });
    expect(readCoverageView(sp("fc.value=cash_burn")).filter).toBeNull();
    expect(readCoverageView(sp("fc.value=price&fc.state=verified")).filter).toBeNull();
  });

  it("writes defaults by deleting them", () => {
    const v = readCoverageView(sp("fc.sort=shares_age&fc.order=asc&fc.page=2"));
    expect(v).toMatchObject({ sort: "shares_age", order: "asc", page: 2 });
    const back = withEntries(sp("fc.open=1"), coverageViewEntries({ ...v, sort: "cards", order: "desc", page: 1 }));
    expect(back.toString()).toBe("fc.open=1");
  });
});

describe("the company page's return address", () => {
  it("carries the Admin view in ?back=", () => {
    const view = "/admin/facts-flags?sc.page=2&cb.flag=ytd-raw";
    const path = companyFactsPath("sec-1", null, view);
    expect(path.startsWith("/admin/facts/sec-1?")).toBe(true);
    expect(new URLSearchParams(path.split("?")[1]).get(BACK)).toBe(view);
    expect(companyFactsPath("sec-1", "2026-06-01")).toBe("/admin/facts/sec-1?asof=2026-06-01");
  });

  it("accepts only an Admin path", () => {
    expect(safeAdminBack("/admin/facts-flags?sc.page=2")).toBe("/admin/facts-flags?sc.page=2");
    for (const bad of [null, "", "/settings/profile", "https://example.com/admin/", "//example.com/admin/", "/admin\\x", "admin/x"]) {
      expect(safeAdminBack(bad)).toBeNull();
    }
  });
});
