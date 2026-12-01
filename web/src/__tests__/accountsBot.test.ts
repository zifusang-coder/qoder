import { describe, expect, it } from "vitest";
import { botLoginStateLabel, isBotLoginTerminal } from "../botSessions";

describe("扫码登录轮询状态", () => {
  it("终态判断：confirmed/expired 停止轮询", () => {
    expect(isBotLoginTerminal("confirmed")).toBe(true);
    expect(isBotLoginTerminal("expired")).toBe(true);
    expect(isBotLoginTerminal("pending")).toBe(false);
    expect(isBotLoginTerminal("scanned")).toBe(false);
    expect(isBotLoginTerminal("")).toBe(false);
    expect(isBotLoginTerminal(undefined)).toBe(false);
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
