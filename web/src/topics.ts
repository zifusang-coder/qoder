export interface TrendWatch {
  id: string;
  keyword: string;
  platform: string;
  min_heat: number;
  enabled: boolean;
}

export interface TrendItem {
  id: string;
  platform: string;
  title: string;
  url: string;
  heat: number | null;
  rank: number | null;
  fetched_at: string;
  matched: boolean;
}

export interface TopicIdea {
  id: string;
  title: string;
  angle: string;
  status: string;
  project_id: string | null;
  source_trend_id: string | null;
  created_at: string;
}

export interface TrendList {
  items: TrendItem[];
}

export interface WatchList {
  items: TrendWatch[];
}

export interface TopicList {
  items: TopicIdea[];
}

const PLATFORM_LABELS: Record<string, string> = {
  weibo: "微博",
  zhihu: "知乎",
  toutiao: "头条",
};

const STATUS_LABELS: Record<string, string> = {
  suggested: "待确认",
  selected: "已采用",
  archived: "已归档",
};

export function trendPlatformLabel(platform: string): string {
  return PLATFORM_LABELS[platform] ?? platform;
}

export function topicStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function matchesWatch(
  title: string,
  watch: Pick<TrendWatch, "keyword" | "platform">,
  platform?: string,
): boolean {
  if (watch.platform && platform && watch.platform !== platform) return false;
  return title.toLowerCase().includes(watch.keyword.toLowerCase());
}