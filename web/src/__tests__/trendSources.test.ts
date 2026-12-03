import { describe, expect, it } from "vitest";
import {
  relativeTime,
  sourceBadge,
  trendSourcePlatformLabel,
} from "../trendSources";

const NOW = new Date("2026-11-30T12:00:00Z");

describe("sourceBadge", () => {
  it("maps the four health states to labels and classes", () => {
    expect(sourceBadge("normal")).toEqual({
      label: "正常",
      cls: "badge bg-mint-100 text-mint-700",
    });
    expect(sourceBadge("degraded").label).toBe("降级");
    expect(sourceBadge("degraded").cls).toContain("honey");
    expect(sourceBadge("failed").label).toBe("失败");
    expect(sourceBadge("failed").cls).toContain("coral");
    expect(sourceBadge("unknown").label).toBe("未采集");
    expect(sourceBadge("unknown").cls).toContain("ink");
  });

  it("falls back to 未采集 for unexpected status", () => {
    expect(sourceBadge("whatever").label).toBe("未采集");
  });
});

describe("relativeTime", () => {
  it("formats minutes under one hour", () => {
    expect(relativeTime("2026-11-30T11:31:00Z", NOW)).toBe("29 分钟前");
    expect(relativeTime("2026-11-30T11:59:30Z", NOW)).toBe("1 分钟前");
  });

  it("formats hours under one day", () => {
    expect(relativeTime("2026-11-30T07:00:00Z", NOW)).toBe("5 小时前");
    expect(relativeTime("2026-11-29T13:00:00Z", NOW)).toBe("23 小时前");
  });

  it("formats days at or beyond one day", () => {
    expect(relativeTime("2026-11-27T12:00:00Z", NOW)).toBe("3 天前");
    expect(relativeTime("2026-11-29T11:00:00Z", NOW)).toBe("1 天前");
  });

  it("handles null and invalid timestamps", () => {
    expect(relativeTime(null, NOW)).toBe("尚未成功");
    expect(relativeTime("not-a-date", NOW)).toBe("尚未成功");
  });
});

describe("trendSourcePlatformLabel", () => {
  it("labels known platforms and passes through unknown", () => {
    expect(trendSourcePlatformLabel("weibo")).toBe("微博");
    expect(trendSourcePlatformLabel("zhihu")).toBe("知乎");
    expect(trendSourcePlatformLabel("toutiao")).toBe("头条");
    expect(trendSourcePlatformLabel("aggregator")).toBe("聚合源");
    expect(trendSourcePlatformLabel("other")).toBe("other");
  });
});
