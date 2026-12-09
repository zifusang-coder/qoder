import { describe, expect, it } from "vitest";

import { ApiError } from "../client";
import {
  ERROR_COPY,
  capabilityHint,
  commentNickname,
  commentStatusLabel,
  wechatErrorText,
  type WechatArticleList,
  type WechatArticleRow,
  type WechatCommentRow,
} from "../wechatComments";

const ERROR_CODES = [
  "wechat_comment_unsupported",
  "wechat_ip_not_allowed",
  "wechat_rate_limited",
  "wechat_metrics_denied",
  "wechat_metrics_failed",
  "wechat_comment_failed",
  "wechat_comment_no_article",
];

const ERROR_HINTS: Record<string, string> = {
  wechat_comment_unsupported: "不支持留言",
  wechat_ip_not_allowed: "白名单",
  wechat_rate_limited: "稍后重试",
  wechat_metrics_denied: "权限不足",
  wechat_metrics_failed: "调用失败",
  wechat_comment_failed: "留言接口调用失败",
  wechat_comment_no_article: "关联文章",
};

describe("wechat comments helpers", () => {
  it("labels capability states", () => {
    expect(capabilityHint("unavailable")).toContain("不可用");
    expect(capabilityHint("unknown")).toContain("尚未确认");
    expect(capabilityHint("available")).toContain("已开通");
    // Unexpected states fall through to the "not yet confirmed" copy.
    expect(capabilityHint("")).toContain("尚未确认");
  });

  it("labels elected comments", () => {
    expect(commentStatusLabel(true)).toBe("精选");
    expect(commentStatusLabel(false)).toBe("普通");
  });

  it("falls back to 读者 for empty nicknames", () => {
    expect(commentNickname("")).toBe("读者");
    expect(commentNickname("   ")).toBe("读者");
    expect(commentNickname("小明")).toBe("小明");
  });

  it("maps every backend error code to actionable copy", () => {
    expect(Object.keys(ERROR_COPY).sort()).toEqual([...ERROR_CODES].sort());
    expect(Object.keys(ERROR_HINTS).sort()).toEqual([...ERROR_CODES].sort());
    for (const code of ERROR_CODES) {
      const copy = wechatErrorText(new ApiError(409, code, "x"));
      // 逐码锁定关键词，避免只靠长度判断文案是否退化。
      expect(copy).toContain(ERROR_HINTS[code]);
      // 面向运营的文案：不提 token / access_token。
      expect(copy.toLowerCase()).not.toContain("token");
    }
  });

  it("maps representative error codes to the expected hints", () => {
    expect(
      wechatErrorText(new ApiError(409, "wechat_ip_not_allowed", "x")),
    ).toContain("白名单");
    expect(
      wechatErrorText(new ApiError(429, "wechat_rate_limited", "x")),
    ).toContain("稍后");
    expect(
      wechatErrorText(new ApiError(409, "wechat_comment_unsupported", "x")),
    ).toContain("留言");
    expect(
      wechatErrorText(new ApiError(409, "wechat_comment_no_article", "x")),
    ).toContain("关联文章");
  });

  it("falls back to the error message when the code is unmapped", () => {
    expect(wechatErrorText(new Error("其他"))).toBe("其他");
    expect(wechatErrorText(new ApiError(404, "article_not_found", "文章不存在"))).toBe(
      "文章不存在",
    );
    expect(wechatErrorText(new ApiError(404, "comment_not_found", ""))).toBe(
      "请求失败",
    );
    expect(wechatErrorText("boom")).toBe("请求失败");
    expect(wechatErrorText(null)).toBe("请求失败");
  });

  it("covers the API row shapes", () => {
    const article: WechatArticleRow = {
      id: "a1",
      account_id: "acc1",
      job_id: null,
      title: "标题",
      article_url: "https://mp.weixin.qq.com/s/x",
      publish_id: null,
      article_id: "art1",
      msg_data_id: null,
      published_at: "2026-12-01T00:00:00Z",
      comment_capability: "available",
      synced_at: null,
      comment_count: 3,
    };
    const list: WechatArticleList = { items: [article] };
    expect(list.items[0].comment_capability).toBe("available");

    const comment: WechatCommentRow = {
      id: "c1",
      article_id: "art1",
      nickname: "",
      content: "写得好",
      platform_created_at: null,
      is_elected: true,
      reply_content: "",
      reply_at: null,
    };
    expect(commentStatusLabel(comment.is_elected)).toBe("精选");
    expect(commentNickname(comment.nickname)).toBe("读者");
  });
});
