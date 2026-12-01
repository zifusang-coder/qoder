export interface TrendSource {
  platform: string;
  status: string;
  consecutive_failures: number;
  last_success_at: string | null;
  last_error_code: string;
}

export interface TrendSourceList {
  items: TrendSource[];
}

const PLATFORM_LABELS: Record<string, string> = {
  weibo: "微博",
  zhihu: "知乎",
  toutiao: "头条",
  aggregator: "聚合源",
};

const STATUS_BADGES: Record<string, { label: string; cls: string }> = {
  normal: { label: "正常", cls: "badge bg-mint-100 text-mint-700" },
  degraded: { label: "降级", cls: "badge bg-honey-100 text-honey-700" },
  failed: { label: "失败", cls: "badge bg-coral-50 text-coral-700" },
  unknown: { label: "未采集", cls: "badge bg-line text-ink-500" },
};

const MINUTE_MS = 60_000;
const HOUR_MS = 60 * MINUTE_MS;
const DAY_MS = 24 * HOUR_MS;

export function trendSourcePlatformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform;
}

export function sourceBadge(status: string): { label: string; cls: string } {
  return STATUS_BADGES[status] ?? STATUS_BADGES.unknown;
}

export function relativeTime(value: string | null, now: Date = new Date()): string {
  if (!value) return "尚未成功";
  const time = new Date(value).getTime();
  if (Number.isNaN(time)) return "尚未成功";
  const diff = now.getTime() - time;
  if (diff < HOUR_MS) return `${Math.max(1, Math.floor(diff / MINUTE_MS))} 分钟前`;
  if (diff < DAY_MS) return `${Math.floor(diff / HOUR_MS)} 小时前`;
  return `${Math.floor(diff / DAY_MS)} 天前`;
}
