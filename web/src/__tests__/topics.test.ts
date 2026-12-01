import { describe, expect, it } from "vitest";
import { matchesWatch, topicStatusLabel, trendPlatformLabel } from "../topics";

describe("topics helpers", () => {
  it("matches keyword case-insensitively and respects platform", () => {
    expect(matchesWatch("AI 写作工具", { keyword: "ai", platform: "" })).toBe(true);
    expect(matchesWatch("AI 写作工具", { keyword: "ai", platform: "zhihu" })).toBe(true);
    expect(matchesWatch("AI 写作工具", { keyword: "AI", platform: "zhihu" }, "weibo")).toBe(false);
    expect(matchesWatch("影视热点", { keyword: "AI", platform: "" })).toBe(false);
  });

  it("labels topic status and platforms", () => {
    expect(topicStatusLabel("suggested")).toBe("待确认");
    expect(topicStatusLabel("selected")).toBe("已采用");
    expect(topicStatusLabel("archived")).toBe("已归档");
    expect(trendPlatformLabel("weibo")).toBe("微博");
    expect(trendPlatformLabel("unknown")).toBe("unknown");
  });
});