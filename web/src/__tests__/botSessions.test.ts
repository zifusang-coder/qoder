import { describe, expect, it } from "vitest";
import { FALLBACK_PLATFORMS } from "../platforms";
import {
  BOT_LOGIN_POLL_MS,
  browserEnabledSessionLabel,
  browserPlatformKeys,
  browserPlatforms,
  isBrowserPlatform,
  qrDataUrl,
  sessionStatusLabel,
} from "../botSessions";

describe("浏览器会话纯函数", () => {
  it("browserPlatforms 从注册表 meta_fields 派生四个浏览器平台", () => {
    expect(browserPlatforms).toEqual([
      "xiaohongshu",
      "kuaishou",
      "channels",
      "bilibili",
    ]);
    expect(browserPlatformKeys(FALLBACK_PLATFORMS)).toEqual(browserPlatforms);
    expect(browserPlatformKeys([])).toEqual([]);
  });

  it("isBrowserPlatform 按注册表判断浏览器平台", () => {
    expect(isBrowserPlatform("xiaohongshu")).toBe(true);
    expect(isBrowserPlatform("bilibili")).toBe(true);
    expect(isBrowserPlatform("wechat")).toBe(false);
    expect(isBrowserPlatform("zhihu")).toBe(false);
  });

  it("sessionStatusLabel 映射 有效/已失效/未登录", () => {
    expect(sessionStatusLabel(true)).toBe("有效");
    expect(sessionStatusLabel(false)).toBe("已失效");
    expect(sessionStatusLabel(null)).toBe("未登录");
    expect(sessionStatusLabel(undefined)).toBe("未登录");
  });

  it("browserEnabledSessionLabel 保留 undefined 为未登录，不把未登录压成已失效", () => {
    // 从未登录过的浏览器账号：meta 无 browser_enabled（后端只在确认/检查后写入）
    expect(browserEnabledSessionLabel(undefined)).toBe("未登录");
    expect(browserEnabledSessionLabel({})).toBe("未登录");
    expect(browserEnabledSessionLabel({ author: "运营" })).toBe("未登录");
    // 布尔值正常映射
    expect(browserEnabledSessionLabel({ browser_enabled: true })).toBe("有效");
    expect(
      browserEnabledSessionLabel({ browser_enabled: false }),
    ).toBe("已失效");
    // 非布尔脏数据按未知处理，不猜测为 false
    expect(
      browserEnabledSessionLabel({ browser_enabled: "true" }),
    ).toBe("未登录");
    expect(browserEnabledSessionLabel({ browser_enabled: 0 })).toBe("未登录");
  });

  it("qrDataUrl 生成 data URL，空或非法输入返回空串", () => {
    expect(qrDataUrl("QUJD")).toBe("data:image/png;base64,QUJD");
    expect(qrDataUrl("")).toBe("");
    expect(qrDataUrl("   ")).toBe("");
    expect(qrDataUrl(undefined as unknown as string)).toBe("");
    expect(qrDataUrl(123 as unknown as string)).toBe("");
  });

  it("扫码轮询间隔为 3 秒", () => {
    expect(BOT_LOGIN_POLL_MS).toBe(3000);
  });
});
