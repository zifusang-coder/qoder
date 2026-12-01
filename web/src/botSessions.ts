import { FALLBACK_PLATFORMS, type PlatformSpec } from "./platforms";

/** 浏览器平台在注册表 meta_fields 中声明的会话开关字段。 */
const BROWSER_META_FIELD = "browser_enabled";

/** 扫码登录状态轮询间隔。 */
export const BOT_LOGIN_POLL_MS = 3000;

/** 扫码登录状态的后端枚举。 */
export type BotLoginState =
  | "pending"
  | "scanned"
  | "confirmed"
  | "expired";

export interface BotLoginStart {
  session_id: string;
  qr_png_base64: string;
}

export interface BotLoginStatus {
  state: BotLoginState;
  account_id: string;
}

export interface BotSessionStatus {
  valid: boolean;
  checked_at: string;
}

export function browserPlatformKeys(
  specs: PlatformSpec[] = FALLBACK_PLATFORMS,
): string[] {
  return specs
    .filter((spec) => spec.meta_fields.includes(BROWSER_META_FIELD))
    .map((spec) => spec.key);
}

export const browserPlatforms: readonly string[] = browserPlatformKeys();

export function isBrowserPlatform(
  platform: string,
  specs: PlatformSpec[] = FALLBACK_PLATFORMS,
): boolean {
  return browserPlatformKeys(specs).includes(platform);
}

export function sessionStatusLabel(valid: boolean | null | undefined): string {
  if (valid === true) return "有效";
  if (valid === false) return "已失效";
  return "未登录";
}

/**
 * 账号 meta.browser_enabled 的会话状态文案。
 * 后端只在扫码确认/会话检查后写入该字段，undefined 是「从未登录」的正常状态，
 * 不能被压成 false；非布尔脏数据同样按未知处理。
 */
export function browserEnabledSessionLabel(
  meta: Record<string, unknown> | undefined,
): string {
  const enabled = meta?.browser_enabled;
  return sessionStatusLabel(
    typeof enabled === "boolean" ? enabled : undefined,
  );
}

export function qrDataUrl(pngBase64: string): string {
  if (typeof pngBase64 !== "string" || pngBase64.trim() === "") return "";
  return `data:image/png;base64,${pngBase64}`;
}

export function isBotLoginTerminal(state: string | undefined): boolean {
  return state === "confirmed" || state === "expired";
}

/**
 * 扫码登录轮询间隔：查询出错（如机器人重启后 404）立即停止，
 * 终态停止，其余按固定间隔继续。
 */
export function botLoginRefetchInterval(
  error: unknown,
  state: string | undefined,
): number | false {
  if (error !== null && error !== undefined) return false;
  return isBotLoginTerminal(state) ? false : BOT_LOGIN_POLL_MS;
}

const BOT_LOGIN_STATE_LABELS: Record<string, string> = {
  pending: "等待扫码",
  scanned: "已扫码，待确认",
  confirmed: "已确认",
  expired: "二维码已过期",
};

export function botLoginStateLabel(state: string | undefined): string {
  if (!state) return BOT_LOGIN_STATE_LABELS.pending;
  return BOT_LOGIN_STATE_LABELS[state] ?? state;
}
