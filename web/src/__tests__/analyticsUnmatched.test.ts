import { describe, expect, it } from "vitest";

import { assignDisabled, unmatchedMetricsSummary } from "../analyticsUnmatched";

describe("unmatchedMetricsSummary", () => {
  it("sums daily metrics", () => {
    expect(
      unmatchedMetricsSummary({
        daily: {
          "2026-11-25": { views: 10, likes: 1, shares: 2, saves: 0 },
          "2026-11-26": { views: 5, likes: 0, shares: 1, saves: 1 },
        },
        totals: {},
      }),
    ).toEqual({ views: 15, likes: 1, shares: 3, saves: 1 });
  });

  it("tolerates missing fields and empty metrics", () => {
    expect(unmatchedMetricsSummary({})).toEqual({
      views: 0, likes: 0, shares: 0, saves: 0,
    });
    expect(
      unmatchedMetricsSummary({ daily: { "2026-11-25": { views: 3 } } }),
    ).toEqual({ views: 3, likes: 0, shares: 0, saves: 0 });
  });
});

describe("assignDisabled", () => {
  it("disables empty selection", () => {
    expect(assignDisabled("")).toBe(true);
    expect(assignDisabled("  ")).toBe(true);
    expect(assignDisabled("abc")).toBe(false);
  });
});
