import { describe, expect, it } from "vitest";

import { leftWords, mergeHeld, type Held } from "../heldRows";

// The decided-rows hold (heldRows.ts, WB#2): a list keeps its rows as first shown until its view changes; a row that
// left the server's page stays, marked "decided" when the steward wrote on that company since the rows were first
// shown and "moved" otherwise; a company that comes back loses the mark; one that slid into the page is appended.

const T0 = 1_000;

function seed(ids: string[], key = "v1"): Held {
  return mergeHeld(null, key, ids, [], T0);
}

describe("mergeHeld", () => {
  it("seeds from the view's first answer, and waits while there is none", () => {
    const waiting = mergeHeld(null, "v1", null, [], T0);
    expect(waiting).toEqual({ viewKey: "v1", seededAt: null, order: [], left: {} });
    expect(mergeHeld(waiting, "v1", null, [], T0 + 5)).toBe(waiting);
    expect(mergeHeld(waiting, "v1", ["a", "b"], [], T0 + 5)).toEqual({
      viewKey: "v1",
      seededAt: T0 + 5,
      order: ["a", "b"],
      left: {},
    });
  });

  it("returns the same object when nothing changed, so a render loop cannot start", () => {
    const h = seed(["a", "b", "c"]);
    expect(mergeHeld(h, "v1", ["a", "b", "c"], [], T0 + 1)).toBe(h);
    expect(mergeHeld(h, "v1", null, [], T0 + 1)).toBe(h);
  });

  it("a row the steward wrote on since the seed, gone from the page, is held in place as decided", () => {
    const h = seed(["a", "b", "c"]);
    const next = mergeHeld(h, "v1", ["a", "c"], [{ securityId: "b", at: T0 + 10 }], T0 + 20);
    expect(next.order).toEqual(["a", "b", "c"]);
    expect(next.left).toEqual({ b: "decided" });
    expect(next.seededAt).toBe(T0);
  });

  it("a row gone with no write on it (or only a write from before the seed) is held as moved", () => {
    const h = seed(["a", "b", "c"]);
    const next = mergeHeld(h, "v1", ["b", "c"], [{ securityId: "a", at: T0 - 1 }, { securityId: "z", at: T0 + 1 }], T0);
    expect(next.left).toEqual({ a: "moved" });
  });

  it("the mark is fixed when the row leaves: a later write does not relabel it", () => {
    const h = mergeHeld(seed(["a", "b"]), "v1", ["b"], [], T0 + 1);
    expect(h.left).toEqual({ a: "moved" });
    expect(mergeHeld(h, "v1", ["b"], [{ securityId: "a", at: T0 + 2 }], T0 + 3)).toBe(h);
  });

  it("a company that slid into the page is appended at the bottom, so Next skips nothing", () => {
    const h = seed(["a", "b", "c"]);
    const next = mergeHeld(h, "v1", ["a", "c", "d"], [{ securityId: "b", at: T0 }], T0 + 1);
    expect(next.order).toEqual(["a", "b", "c", "d"]);
    expect(next.left).toEqual({ b: "decided" });
  });

  it("a company that comes back (an Undo) loses the mark and keeps its place", () => {
    const gone = mergeHeld(seed(["a", "b", "c"]), "v1", ["a", "c"], [{ securityId: "b", at: T0 }], T0 + 1);
    const back = mergeHeld(gone, "v1", ["a", "b", "c"], [{ securityId: "b", at: T0 }], T0 + 2);
    expect(back.order).toEqual(["a", "b", "c"]);
    expect(back.left).toEqual({});
  });

  it("a view change (page, sort, filter or size) starts over from the new view's answer", () => {
    const gone = mergeHeld(seed(["a", "b"]), "v1", ["a"], [{ securityId: "b", at: T0 }], T0 + 1);
    const loading = mergeHeld(gone, "v2", null, [], T0 + 2);
    expect(loading).toEqual({ viewKey: "v2", seededAt: null, order: [], left: {} });
    expect(mergeHeld(loading, "v2", ["x", "y"], [], T0 + 3)).toEqual({
      viewKey: "v2",
      seededAt: T0 + 3,
      order: ["x", "y"],
      left: {},
    });
  });

  it("words: quiet, and true to why", () => {
    expect(leftWords("decided")).toBe("decided just now");
    expect(leftWords("moved")).toBe("moved off this page");
  });
});
