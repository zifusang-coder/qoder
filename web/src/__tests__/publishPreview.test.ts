import { describe, expect, it } from "vitest";
import {
  needsBodyFetch,
  previewBodyText,
  resolvePreviewBody,
} from "../publishPreview";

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

describe("resolvePreviewBody", () => {
  it("keeps the body untouched when there are no asset refs", async () => {
    const body = "纯文字正文";
    const out = await resolvePreviewBody(body, async () => {
      throw new Error("must not request preview urls");
    });
    expect(out).toBe(body);
  });

  it("swaps nm-asset refs with signed urls", async () => {
    const id = "3f7c2b1a-9d4e-4c5b-8a6f-0e1d2c3b4a59";
    const body = `前文\n![图](nm-asset:${id})\n后文`;
    const out = await resolvePreviewBody(body, async (refs) => {
      expect(refs).toEqual([`nm-asset:${id}`]);
      return { [`nm-asset:${id}`]: "/api/assets/files/signed?asset=x" };
    });
    expect(out).toContain("![图](/api/assets/files/signed?asset=x)");
    expect(out).not.toContain("nm-asset:");
  });

  it("falls back to the raw body when url resolution fails", async () => {
    const id = "3f7c2b1a-9d4e-4c5b-8a6f-0e1d2c3b4a59";
    const body = `![图](nm-asset:${id})`;
    const out = await resolvePreviewBody(body, async () => {
      throw new Error("network down");
    });
    expect(out).toBe(body);
  });
});
