import { describe, expect, it } from "vitest";
import {
  BOT_LOGIN_POLL_MS,
  botLoginRefetchInterval,
  botLoginStateLabel,
  isBotLoginTerminal,
} from "../botSessions";

describe("扫码登录轮询状态", () => {
  it("终态判断：confirmed/expired 停止轮询", () => {
    expect(isBotLoginTerminal("confirmed")).toBe(true);
    expect(isBotLoginTerminal("expired")).toBe(true);
    expect(isBotLoginTerminal("pending")).toBe(false);
    expect(isBotLoginTerminal("scanned")).toBe(false);
    expect(isBotLoginTerminal("")).toBe(false);
    expect(isBotLoginTerminal(undefined)).toBe(false);
  });

  it("轮询间隔：非终态按 3 秒继续，终态停止", () => {
    expect(botLoginRefetchInterval(null, "pending")).toBe(BOT_LOGIN_POLL_MS);
    expect(botLoginRefetchInterval(null, "scanned")).toBe(BOT_LOGIN_POLL_MS);
    expect(botLoginRefetchInterval(null, undefined)).toBe(BOT_LOGIN_POLL_MS);
    expect(botLoginRefetchInterval(null, "confirmed")).toBe(false);
    expect(botLoginRefetchInterval(null, "expired")).toBe(false);
  });

  it("查询出错（如机器人重启后 404）立即停止轮询，即使状态仍非终态", () => {
    const error = new Error("404 Not Found");
    expect(botLoginRefetchInterval(error, "pending")).toBe(false);
    expect(botLoginRefetchInterval(error, "scanned")).toBe(false);
    // 有旧 data 但当前请求失败时同样停止
    expect(botLoginRefetchInterval(error, undefined)).toBe(false);
    // 无错误、无数据时保持轮询
    expect(botLoginRefetchInterval(null, undefined)).toBe(BOT_LOGIN_POLL_MS);
  });

  it("状态文案映射，未知状态原样返回", () => {
    expect(botLoginStateLabel("pending")).toBe("等待扫码");
    expect(botLoginStateLabel("scanned")).toBe("已扫码，待确认");
    expect(botLoginStateLabel("confirmed")).toBe("已确认");
    expect(botLoginStateLabel("expired")).toBe("二维码已过期");
    expect(botLoginStateLabel("weird")).toBe("weird");
    expect(botLoginStateLabel("")).toBe("等待扫码");
    expect(botLoginStateLabel(undefined)).toBe("等待扫码");
  });
});
