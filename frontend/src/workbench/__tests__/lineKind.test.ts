import { describe, expect, it } from "vitest";
import { ambiguousNote, LINE_KIND_LABEL, lineKindLabel } from "../lineKind";

describe("one-company pick list labels (S32)", () => {
  it("labels every kind the drafter sends, in plain words", () => {
    expect(LINE_KIND_LABEL).toEqual({
      common: "common",
      share_class: "share class",
      other: "other line",
      preferred: "preferred",
      unit: "unit",
      warrant: "warrant",
      right: "right",
    });
  });

  it("a candidate with no kind gets no label (not a one-company pick)", () => {
    expect(lineKindLabel(null)).toBeNull();
    expect(lineKindLabel(undefined)).toBeNull();
    expect(lineKindLabel("other")).toBe("other line");
  });

  it("a tracking stock or a Nasdaq class is never labeled common", () => {
    // the drafter sends "other" for lines the ticker form can't tell apart; the label must say so
    expect(lineKindLabel("other")).not.toMatch(/common/);
    expect(lineKindLabel("share_class")).not.toMatch(/common/);
  });

  it("the drafter's one-company note replaces the generic redomicile note", () => {
    expect(ambiguousNote("All 2 exact matches are lines of one company (CIK 1).")).toBe(
      "All 2 exact matches are lines of one company (CIK 1).",
    );
    expect(ambiguousNote(null)).toMatch(/redomicile/);
    expect(ambiguousNote(undefined)).toMatch(/redomicile/);
  });
});
