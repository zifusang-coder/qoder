import { FALLBACK_PLATFORMS, type PlatformSpec } from "./platforms";

/** 浏览器平台在注册表 meta_fields 中声明的会话开关字段。 */
const BROWSER_META_FIELD = "browser_enabled";

/** 扫码登录状态轮询间隔。 */
export const BOT_LOGIN_POLL_MS = 3000;

export interface BotLoginStart {
  session_id: string;
  qr_png_base64: string;
}

export interface BotLoginStatus {
  state: string;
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

export function qrDataUrl(pngBase64: string): string {
  if (typeof pngBase64 !== "string" || pngBase64.trim() === "") return "";
  return `data:image/png;base64,${pngBase64}`;
}

export function isBotLoginTerminal(state: string | undefined): boolean {
  return state === "confirmed" || state === "expired";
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
