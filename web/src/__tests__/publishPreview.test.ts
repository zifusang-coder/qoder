import { describe, expect, it } from "vitest";
import { needsBodyFetch, previewBodyText } from "../publishPreview";

describe("发布预览正文状态", () => {
  it("仅未缓存且公众号需要拉取", () => {
    expect(needsBodyFetch(undefined, "wechat")).toBe(true);
    expect(needsBodyFetch(undefined, "douyin")).toBe(false);
    expect(needsBodyFetch({ status: "loading", body: "" }, "wechat")).toBe(
      false,
    );
    expect(needsBodyFetch({ status: "error", body: "" }, "wechat")).toBe(false);
  });

  it("只有 ok 状态才产出正文", () => {
    expect(previewBodyText(undefined)).toBe("");
    expect(previewBodyText({ status: "loading", body: "" })).toBe("");
    expect(previewBodyText({ status: "error", body: "" })).toBe("");
    expect(previewBodyText({ status: "ok", body: "# 标题" })).toBe("# 标题");
  });
});
