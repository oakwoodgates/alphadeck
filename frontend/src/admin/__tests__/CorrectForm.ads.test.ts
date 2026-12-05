import { describe, expect, it } from "vitest";

import { blankInit, correctBody } from "../CorrectForm";
import { valueWords } from "../factWords";

// The ADS ratio in the steward's Correct form (W4): a fraction is a ratio (Genmab's ADS is one-tenth of a share), a
// later ratio change rides with "known", and an ended ADR program needs its day before the form can send.

const base = { ...blankInit, shares: "64000000", sourceRef: "https://www.sec.gov/x", eventDate: "2025-12-31" };

describe("the Correct form's ADS ratio", () => {
  it("sends a fractional ratio as a number", () => {
    expect(correctBody("shares_outstanding", { ...base, adsStatus: "known", adsRatio: "0.1" })).toMatchObject({
      ads_ratio: 0.1,
      ads_ratio_status: "known",
    });
  });

  it("refuses a ratio that is not above zero", () => {
    expect(correctBody("shares_outstanding", { ...base, adsStatus: "known", adsRatio: "0" })).toBeNull();
  });

  it("carries a ratio change after the count with a known ratio", () => {
    const body = correctBody("shares_outstanding", {
      ...base,
      adsStatus: "known",
      adsRatio: "2",
      adsChangesOn: "2026-03-03",
    });
    expect(body).toMatchObject({ ads_ratio: 2, ads_ratio_status: "known", ads_ratio_changes_on: "2026-03-03" });
  });

  it("needs the day an ADR program ended, and sends no ratio with it", () => {
    expect(correctBody("shares_outstanding", { ...base, adsStatus: "terminated" })).toBeNull();
    const body = correctBody("shares_outstanding", { ...base, adsStatus: "terminated", adsChangesOn: "2026-02-02" });
    expect(body).toMatchObject({ ads_ratio_status: "terminated", ads_ratio_changes_on: "2026-02-02" });
    expect(body).not.toHaveProperty("ads_ratio");
  });

  it("says the value in words", () => {
    expect(valueWords("shares_outstanding", { shares: 64000000, ads_ratio: 0.1, ads_ratio_status: "known" })).toBe(
      "64,000,000 shares, ADS ratio 0.1",
    );
    expect(
      valueWords("shares_outstanding", {
        shares: 39165806,
        ads_ratio: 2,
        ads_ratio_status: "known",
        ads_ratio_changes_on: "2026-03-03",
      }),
    ).toBe("39,165,806 shares, ADS ratio 2 (changes on 2026-03-03)");
    expect(
      valueWords("shares_outstanding", {
        shares: 1550907927,
        ads_ratio: null,
        ads_ratio_status: "terminated",
        ads_ratio_changes_on: "2026-02-02",
      }),
    ).toBe("1,550,907,927 shares, ADR program ended on 2026-02-02");
  });

  it("sends the share basis the count is stated on, and never one before the count's date", () => {
    const body = correctBody("shares_outstanding", { ...base, countBasis: "2026-02-17" });
    expect(body).toMatchObject({ count_basis_date: "2026-02-17" });
    expect(correctBody("shares_outstanding", { ...base, countBasis: "2025-12-31" })).toMatchObject({
      count_basis_date: "2025-12-31",
    });
    expect(correctBody("shares_outstanding", { ...base, countBasis: "2025-12-30" })).toBeNull();
    expect(correctBody("shares_outstanding", base)).not.toHaveProperty("count_basis_date");
  });

  it("sends the day the ratio was read only with a known ratio", () => {
    const known = correctBody("shares_outstanding", {
      ...base,
      adsStatus: "known",
      adsRatio: "20",
      adsReadOn: "2026-04-30",
    });
    expect(known).toMatchObject({ ads_ratio: 20, ads_ratio_read_on: "2026-04-30" });
    const unread = correctBody("shares_outstanding", { ...base, adsStatus: "unread", adsReadOn: "2026-04-30" });
    expect(unread).not.toHaveProperty("ads_ratio_read_on");
  });
});
