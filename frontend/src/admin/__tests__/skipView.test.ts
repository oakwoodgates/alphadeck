import { describe, expect, it } from "vitest";

import { openedSkipView, readSkipView, skipQuery, skipViewEntries, sortedSkipView } from "../skipView";

// The Skipped filings card's view in the URL (sk.*): defaults are absent params, a malformed value reads as the
// default, and the round trip is exact.

const read = (qs: string) => readSkipView(new URLSearchParams(qs));

describe("skipView", () => {
  it("reads an empty URL as the default view and writes it back as no params", () => {
    const v = read("");
    expect(v).toMatchObject({ kind: null, sort: "filed", dir: "desc", page: 1, size: 25, newOnly: false });
    expect(skipViewEntries(v).every(([, val]) => val == null)).toBe(true);
  });

  it("round-trips a full view", () => {
    const qs =
      "sk.kind=form4_unparseable&sk.q=abc&sk.form=4%2FA&sk.since=2026-01-01&sk.until=2026-02-01&sk.new=1" +
      "&sk.sort=company&sk.dir=desc&sk.page=3&sk.size=50";
    const v = read(qs);
    expect(v).toMatchObject({
      kind: "form4_unparseable",
      q: "abc",
      form: "4/A",
      since: "2026-01-01",
      until: "2026-02-01",
      newOnly: true,
      sort: "company",
      dir: "desc",
      page: 3,
      size: 50,
    });
    const sp = new URLSearchParams();
    for (const [k, val] of skipViewEntries(v)) if (val != null) sp.set(k, val);
    expect(read(sp.toString())).toEqual(v);
    expect(skipQuery(v)).toEqual({
      q: "abc",
      form: "4/A",
      since: "2026-01-01",
      until: "2026-02-01",
      new_only: true,
      sort: "company",
      dir: "desc",
      page: 3,
      page_size: 50,
    });
  });

  it("reads malformed values as defaults", () => {
    const v = read("sk.kind=Bad Kind!&sk.sort=nope&sk.dir=up&sk.page=0&sk.size=7&sk.since=yesterday");
    expect(v).toMatchObject({ kind: null, sort: "filed", dir: "desc", page: 1, size: 25, since: "" });
  });

  it("a header click flips the same column and takes another column's natural order, back to page 1", () => {
    const v = { ...read("sk.kind=k&sk.page=4"), sort: "filed" as const, dir: "desc" as const };
    expect(sortedSkipView(v, "filed")).toMatchObject({ sort: "filed", dir: "asc", page: 1 });
    expect(sortedSkipView(v, "company")).toMatchObject({ sort: "company", dir: "asc", page: 1 });
  });

  it("opening another kind starts from a clean view; closing keeps the page size", () => {
    const v = read("sk.kind=a&sk.q=x&sk.page=2&sk.size=100");
    expect(openedSkipView(v, "b")).toMatchObject({ kind: "b", q: "", page: 1, size: 100 });
    expect(openedSkipView(v, null).kind).toBeNull();
  });
});
