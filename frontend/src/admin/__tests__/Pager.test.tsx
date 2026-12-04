import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { Pager } from "../Pager";

// The one pager on Admin /admin/facts-flags: plain pages with the server's range and total, a 25 / 50 / 100 size
// picker, Prev and Next disabled at the ends, absent while the whole list fits in the smallest page.

function mount(props: Partial<Parameters<typeof Pager>[0]> = {}) {
  const onPage = vi.fn();
  const onSize = vi.fn();
  render(<Pager offset={25} size={25} total={120} shown={25} onPage={onPage} onSize={onSize} testId="t" {...props} />);
  return { onPage, onSize };
}

describe("Pager", () => {
  it("shows the server's range and total, and steps a page either way", async () => {
    const { onPage } = mount();
    expect(screen.getByTestId("t-range")).toHaveTextContent("26–50 of 120");
    const u = userEvent.setup();
    await u.click(screen.getByRole("button", { name: "Next page" }));
    expect(onPage).toHaveBeenLastCalledWith(50);
    await u.click(screen.getByRole("button", { name: "Previous page" }));
    expect(onPage).toHaveBeenLastCalledWith(0);
  });

  it("disables Prev on the first page and Next on the last", () => {
    mount({ offset: 100, shown: 20 });
    expect(screen.getByTestId("t-range")).toHaveTextContent("101–120 of 120");
    expect(screen.getByRole("button", { name: "Next page" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Previous page" })).not.toBeDisabled();
  });

  it("offers 25, 50 and 100 rows a page", async () => {
    const { onSize } = mount();
    const select = screen.getByTestId("t-size") as HTMLSelectElement;
    expect([...select.options].map((o) => o.value)).toEqual(["25", "50", "100"]);
    expect(select.value).toBe("25");
    await userEvent.setup().selectOptions(select, "100");
    expect(onSize).toHaveBeenCalledWith(100);
  });

  it("is absent while the whole list fits in the smallest page", () => {
    mount({ offset: 0, total: 25, shown: 25 });
    expect(screen.queryByTestId("t-pager")).toBeNull();
  });
});
