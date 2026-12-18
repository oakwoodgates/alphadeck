// The silent links (Context, ETFs, Bench): the shared labels and the pure helpers every screen uses.
import { describe, expect, it } from "vitest";

import type { Segment } from "../../api/hooks";
import {
  BENCH,
  CONTEXT,
  DISCOVERED,
  ETFS,
  SILENT_DESCRIPTORS,
  SILENT_LINKS,
  isSilentLink,
  reservedLinkName,
  withSilentLinks,
} from "../useChainDraft";

const seg = (label: string, descriptor: string | null = null): Segment => ({ label, descriptor });
const labelsOf = (segs: Segment[]) => segs.map((s) => s.label);
// the three fixed silent links, in order
const PAIR = [
  seg(CONTEXT, SILENT_DESCRIPTORS[CONTEXT]),
  seg(ETFS, SILENT_DESCRIPTORS[ETFS]),
  seg(BENCH, SILENT_DESCRIPTORS[BENCH]),
];

describe("the pure helpers", () => {
  it("isSilentLink is an EXACT match (and tolerates a member's nullable segment)", () => {
    expect(isSilentLink("Context")).toBe(true);
    expect(isSilentLink("ETFs")).toBe(true);
    expect(isSilentLink("Bench")).toBe(true);
    expect(isSilentLink("context")).toBe(false);
    expect(isSilentLink("etfs")).toBe(false);
    expect(isSilentLink(DISCOVERED)).toBe(false);
    expect(isSilentLink(null)).toBe(false);
    expect(isSilentLink(undefined)).toBe(false);
  });

  it("reservedLinkName is case-insensitive and trimmed, returning the canonical spelling", () => {
    expect(reservedLinkName("context")).toBe("Context");
    expect(reservedLinkName("  BENCH ")).toBe("Bench");
    expect(reservedLinkName(" etfs ")).toBe("ETFs");
    expect(reservedLinkName("ETFS")).toBe("ETFs");
    expect(reservedLinkName("Contextual")).toBeNull();
    expect(reservedLinkName("ETF")).toBeNull();
    expect(reservedLinkName("")).toBeNull();
    expect(reservedLinkName("Discovered")).toBeNull();
  });

  it("SILENT_LINKS is Context, ETFs then Bench (the pinned order — Bench last)", () => {
    expect([...SILENT_LINKS]).toEqual(["Context", "ETFs", "Bench"]);
    expect(SILENT_DESCRIPTORS[ETFS]).toBe(
      "Funds that track the theme: watched for price and fund flow. Never counts toward the call.",
    );
  });

  describe("withSilentLinks", () => {
    it("appends Context then Bench with the fixed descriptors; the real links keep their order", () => {
      expect(withSilentLinks([seg("b"), seg("a", "the a link")])).toEqual([
        seg("b"),
        seg("a", "the a link"),
        ...PAIR,
      ]);
    });
    it("an empty list becomes exactly the pair", () => {
      expect(withSilentLinks([])).toEqual(PAIR);
    });
    it("drops a silent link in ANY case (and any position) and re-appends the canonical pair last", () => {
      const out = withSilentLinks([seg("bench", "x"), seg("a"), seg("CONTEXT"), seg("b"), seg(CONTEXT, "stale")]);
      expect(out).toEqual([seg("a"), seg("b"), ...PAIR]);
    });
    it("replaces drifted silent descriptors with the fixed ones", () => {
      expect(withSilentLinks([seg("a"), seg(CONTEXT, null), seg(BENCH, "old")])).toEqual([seg("a"), ...PAIR]);
    });
    it("is idempotent — an already-normal list comes back as the SAME array", () => {
      const once = withSilentLinks([seg("a")]);
      expect(withSilentLinks(once)).toBe(once);
      expect(withSilentLinks(withSilentLinks(once))).toEqual(once);
    });
    it("leaves Discovered where it is (it is not pinned)", () => {
      expect(labelsOf(withSilentLinks([seg(DISCOVERED), seg("a")]))).toEqual([DISCOVERED, "a", "Context", "ETFs", "Bench"]);
    });
  });
});
