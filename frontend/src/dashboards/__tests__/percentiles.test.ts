import { describe, expect, it } from "vitest";

import { percentiles } from "../percentiles";

describe("percentiles", () => {
  it("is the mid-rank over n - 1, a blank stays blank", () => {
    expect(percentiles([10, 30, 20, null])).toEqual([0, 1, 0.5, null]);
    expect(percentiles([1, 1, 3])).toEqual([0.25, 0.25, 1]);
    expect(percentiles([5])).toEqual([0.5]);
    expect(percentiles([null, null])).toEqual([null, null]);
    expect(percentiles([])).toEqual([]);
  });

  it("reads zero and negative zero as equal", () => {
    expect(percentiles([0, -0, 1])).toEqual([0.25, 0.25, 1]);
  });
});
