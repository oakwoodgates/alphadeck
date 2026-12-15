import { fireEvent, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { describe, expect, it, vi } from "vitest";

import { blankInit, correctBody, CorrectForm } from "../CorrectForm";
import { DECISION_NOTE_HELP, valueWords } from "../factWords";

// The ADS ratio in the steward's Correct form (W4): a fraction is a ratio (Genmab's ADS is one-tenth of a share), a
// later ratio change rides with "known", and an ended ADR program needs its day before the form can send.

// the steward's note is required (at least LIMITS.decisionNoteMin characters) on every Fix
const NOTE = "10-Q cover: 64,000,000 shares as of Dec 31; Massive.com agrees";
const base = { ...blankInit, shares: "64000000", sourceRef: "https://www.sec.gov/x", eventDate: "2025-12-31", note: NOTE };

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

// The number fields are plain text inputs: a number input's stepper, wheel and arrow keys nudged a typed share count
// by one (410568229 became 410568228). The form's own check is then the only one, so it takes a plain decimal only.
describe("the Fix form's number fields", () => {
  const cash = {
    ...blankInit,
    cash: "9000000",
    burn: "1500000",
    sourceRef: "https://www.sec.gov/x",
    eventDate: "2025-12-31",
    note: NOTE,
  };
  const form = (factType: "shares_outstanding" | "cash_burn", init: typeof blankInit, onSave = vi.fn()) => {
    render(createElement(CorrectForm, { factType, init, busy: false, onSave, onCancel: vi.fn() }));
    return onSave;
  };

  it("the share count and the ADS ratio are text inputs, never number inputs", () => {
    form("shares_outstanding", { ...base, adsStatus: "known", adsRatio: "2" });
    for (const label of ["Share count", "ADS ratio"]) {
      const input = screen.getByLabelText(label);
      expect(input).toHaveAttribute("type", "text");
      expect(input).toHaveAttribute("inputmode", "decimal");
      expect(input).not.toHaveAttribute("step");
    }
    expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  });

  it("the cash fields are text inputs, never number inputs", () => {
    form("cash_burn", cash);
    for (const label of [/^Cash \(/, /^Quarterly burn/, /^Of which short-term investments/]) {
      expect(screen.getByLabelText(label)).toHaveAttribute("type", "text");
    }
    expect(screen.queryByRole("spinbutton")).not.toBeInTheDocument();
  });

  it("a valid count produces the same body, to the last digit", () => {
    const want = {
      fact_type: "shares_outstanding",
      shares: 410568229,
      source_ref: "https://www.sec.gov/x",
      event_date: "2025-12-31",
      note: NOTE,
    };
    expect(correctBody("shares_outstanding", { ...base, shares: "410568229" })).toEqual(want);
    expect(correctBody("shares_outstanding", { ...base, shares: " 410568229 " })).toEqual(want);
    expect(correctBody("cash_burn", { ...cash, burn: "-1500000.5", investments: ".5" })).toEqual({
      fact_type: "cash_burn",
      cash_usd: 9000000,
      quarterly_burn_usd: -1500000.5,
      investments_usd: 0.5,
      source_ref: "https://www.sec.gov/x",
      event_date: "2025-12-31",
      note: NOTE,
    });
  });

  it("needs the steward's note, trimmed, at least the server's floor", () => {
    for (const note of ["", "   ", "ok", "x".repeat(19), ` ${"x".repeat(19)} `]) {
      expect(correctBody("shares_outstanding", { ...base, note })).toBeNull();
      expect(correctBody("cash_burn", { ...cash, note })).toBeNull();
    }
    expect(correctBody("shares_outstanding", { ...base, note: ` ${"x".repeat(20)} ` })).toMatchObject({
      note: "x".repeat(20),
    });
  });

  it("typing a count sends that count and the arrow keys leave it alone", () => {
    const onSave = form("shares_outstanding", base);
    const input = screen.getByLabelText("Share count");
    fireEvent.change(input, { target: { value: "410568229" } });
    fireEvent.keyDown(input, { key: "ArrowDown" });
    fireEvent.wheel(input, { deltaY: 100 });
    expect(input).toHaveValue("410568229");
    fireEvent.click(screen.getByRole("button", { name: "Save fix" }));
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ shares: 410568229 }));
  });

  it.each(["12abc", "0x10", "1,000", "410,568,229", "1e3", "+5", "5.", "1.2.3", "1 000", "Infinity", "-", ""])(
    "refuses %j as a number in every number field",
    (bad) => {
      expect(correctBody("shares_outstanding", { ...base, shares: bad })).toBeNull();
      expect(correctBody("cash_burn", { ...cash, cash: bad })).toBeNull();
      expect(correctBody("cash_burn", { ...cash, burn: bad })).toBeNull();
      if (bad !== "") {
        expect(correctBody("shares_outstanding", { ...base, adsStatus: "known", adsRatio: bad })).toBeNull();
        expect(correctBody("cash_burn", { ...cash, investments: bad })).toBeNull();
      }
    },
  );

  it("a count that is not a plain number leaves Save fix disabled", () => {
    form("shares_outstanding", base);
    const save = screen.getByRole("button", { name: "Save fix" });
    expect(save).toBeEnabled();
    for (const bad of ["12abc", "0x10", "1,000"]) {
      fireEvent.change(screen.getByLabelText("Share count"), { target: { value: bad } });
      expect(save).toBeDisabled();
    }
    fireEvent.change(screen.getByLabelText("Share count"), { target: { value: "1000" } });
    expect(save).toBeEnabled();
  });

  it("Save fix waits for the required note, and says what belongs in it", () => {
    const onSave = form("cash_burn", { ...cash, note: "" });
    const save = screen.getByRole("button", { name: "Save fix" });
    expect(save).toBeDisabled();
    expect(screen.getByText(DECISION_NOTE_HELP)).toBeInTheDocument();
    const box = screen.getByLabelText("Fix note (required)");
    fireEvent.change(box, { target: { value: "ok" } });
    expect(save).toBeDisabled();
    fireEvent.change(box, { target: { value: NOTE } });
    expect(save).toBeEnabled();
    fireEvent.click(save);
    expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ note: NOTE }));
  });
});
