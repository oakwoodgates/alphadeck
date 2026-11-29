import { describe, expect, it } from "vitest";

import { editionFrom } from "../../nav";
import {
  cutDay,
  cutNoticeLine,
  editionLabel,
  editionLabelLine,
  editionNote,
  editionTitle,
  isLongLabel,
  isRerun,
  LONG_LABEL_CHARS,
} from "../editions";

// Editions S4 — the switcher's copy and the ?edition= parse, as pure functions.

const RECORD = {
  number: 0,
  label: "the original record",
  causes: [],
  cut: null,
  first_night: "2026-07-10",
  last_night: "2026-10-21",
  n_pages: null,
  n_entries: null,
  n_entries_estimated: null,
  engine_fingerprint: null,
  config_hash: null,
  code_sha: null,
  published_at: null,
};

const ONE = {
  ...RECORD,
  number: 1,
  label: "first re-run",
  causes: ["initial"],
  cut: "2026-10-22T21:59:07.956978+00:00",
  first_night: "2026-06-10",
  n_pages: 659,
  n_entries: 727,
  n_entries_estimated: 727,
};

describe("edition labels", () => {
  it("Edition 0 keeps its short label; a re-run's button names only its number and cut day", () => {
    expect(editionLabel(RECORD)).toBe("Edition 0 · the original record");
    expect(editionLabel(ONE)).toBe("Edition 1 · cut Oct 22");
    expect(editionLabel({ ...ONE, cut: null })).toBe("Edition 1");
  });

  it("the label line carries a re-run's label once; Edition 0 has none", () => {
    expect(editionLabelLine(ONE)).toBe("first re-run");
    expect(editionLabelLine(RECORD)).toBeNull();
    expect(editionLabelLine(null)).toBeNull();
  });

  it("a label is long past LONG_LABEL_CHARS", () => {
    expect(isLongLabel("x".repeat(LONG_LABEL_CHARS))).toBe(false);
    expect(isLongLabel("x".repeat(LONG_LABEL_CHARS + 1))).toBe(true);
  });

  it("the cut notice is built from its fields, never the label", () => {
    const notice = {
      number: 2,
      published_at: "2026-10-24T03:05:00Z",
      n_company_nights_changed: 37,
      unexplained: false,
    };
    expect(cutNoticeLine(notice)).toBe("Edition 2 was cut Oct 23 · 37 company-nights changed");
    expect(cutNoticeLine({ ...notice, n_company_nights_changed: 1, unexplained: true })).toBe(
      "Edition 2 was cut Oct 23 · 1 company-night changed · unexplained change",
    );
  });

  it("the cut is dated on the MARKET calendar (a 02:45 UTC cut is the previous ET evening)", () => {
    expect(cutDay("2026-10-22T02:45:00+00:00")).toBe("Oct 21");
    expect(cutDay(null)).toBeNull();
    expect(cutDay("not a date")).toBeNull();
  });

  it("the hover says what each edition IS", () => {
    expect(editionTitle(RECORD)).toMatch(/^the calls log: what the platform actually said each night/);
    // a re-run's hover leads with its full label (the button names only the edition and its cut day)
    expect(editionTitle(ONE)).toMatch(/^first re-run · today's rules re-run from each company's join date/);
    expect(editionTitle(ONE)).toMatch(/727 of 727 join dates estimated · cut for: initial/);
  });

  it("the quiet note renders for a re-run only", () => {
    expect(editionNote(RECORD)).toBeNull();
    expect(editionNote(null)).toBeNull();
    expect(editionNote(ONE)).toBe(
      "nights Jun 10 – Oct 21 · 727 of 727 join dates estimated · no reconstructed or late nights in a re-run",
    );
  });

  it("only N >= 1 is a re-run", () => {
    expect([isRerun(0), isRerun(null), isRerun(undefined), isRerun(1), isRerun(2)]).toEqual([
      false,
      false,
      false,
      true,
      true,
    ]);
  });
});

describe("?edition= parse", () => {
  it("a whole number reads as itself (0 included); absent and junk read as the server default", () => {
    expect(editionFrom("0")).toBe(0);
    expect(editionFrom("1")).toBe(1);
    expect(editionFrom("12")).toBe(12);
    for (const junk of [null, "", "-1", "1.5", "one", "1e3", "99999"]) expect(editionFrom(junk)).toBeNull();
  });
});
