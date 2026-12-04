import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";

import { Drawer } from "../Drawer";

// The shared Drawer's Escape: by default it closes on the first Escape wherever focus is (the Cockpit, the
// Scoreboard and every other tenant). `escapeLeavesFields` (opt-in, the Admin company panel) makes an Escape inside
// one of the panel's fields only leave the field; a second Escape closes.

function mount(escapeLeavesFields?: boolean) {
  const onClose = vi.fn();
  render(
    <>
      <input data-testid="outside" />
      <Drawer open nonModal onClose={onClose} title="T" escapeLeavesFields={escapeLeavesFields}>
        <input data-testid="field" />
        <textarea data-testid="area" />
        <button type="button" data-testid="btn">
          b
        </button>
      </Drawer>
    </>,
  );
  return onClose;
}

describe("Drawer Escape", () => {
  it("closes on the first Escape by default, even from a field inside the panel", () => {
    const onClose = mount();
    const field = screen.getByTestId("field");
    field.focus();
    fireEvent.keyDown(field, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("with escapeLeavesFields, an Escape in a field inside the panel leaves the field; the next one closes", () => {
    const onClose = mount(true);
    for (const id of ["field", "area"]) {
      onClose.mockClear();
      const el = screen.getByTestId(id);
      el.focus();
      fireEvent.keyDown(el, { key: "Escape" });
      expect(onClose).not.toHaveBeenCalled();
      expect(document.activeElement).not.toBe(el);
      fireEvent.keyDown(document.body, { key: "Escape" });
      expect(onClose).toHaveBeenCalledTimes(1);
    }
  });

  it("with escapeLeavesFields, an Escape on a button in the panel or in a field outside it still closes", () => {
    const onClose = mount(true);
    const btn = screen.getByTestId("btn");
    btn.focus();
    fireEvent.keyDown(btn, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(1);
    const outside = screen.getByTestId("outside");
    outside.focus();
    fireEvent.keyDown(outside, { key: "Escape" });
    expect(onClose).toHaveBeenCalledTimes(2);
  });
});
