import { ApiError } from "./client";

export interface WechatArticleRow {
  id: string;
  account_id: string;
  job_id: string | null;
  title: string;
  article_url: string;
  publish_id: string | null;
  article_id: string | null;
  msg_data_id: string | null;
  published_at: string | null;
  comment_capability: string;
  synced_at: string | null;
  comment_count: number;
}

export interface WechatArticleList {
  items: WechatArticleRow[];
}

export interface WechatCommentRow {
  id: string;
  article_id: string;
  nickname: string;
  content: string;
  platform_created_at: string | null;
  is_elected: boolean;
  reply_content: string;
  reply_at: string | null;
}

// Short aliases kept for call sites that use the plan's shorter names.
export type ArticleRow = WechatArticleRow;
export type ArticleList = WechatArticleList;
export type CommentRow = WechatCommentRow;

export function capabilityHint(capability: string): string {
  if (capability === "available") return "留言能力已开通";
  if (capability === "unavailable") {
    return "留言能力不可用：缺少定位信息或账号无留言权限，请发布后同步或手动关联文章";
  }
  return "留言能力尚未确认，请先同步文章";
}

export function commentStatusLabel(elected: boolean): string {
  return elected ? "精选" : "普通";
}

// WeChat may return an empty nickname for readers who never set one.
export function commentNickname(nickname: string): string {
  const trimmed = (nickname ?? "").trim();
  return trimmed || "读者";
}

export const ERROR_COPY: Record<string, string> = {
  wechat_comment_unsupported:
    "该文章暂不支持留言操作：缺少定位信息或账号无留言权限，请同步文章或检查公众号后台留言设置",
  wechat_ip_not_allowed:
    "公众号 IP 白名单未放行，请将服务器出口 IP 加入公众号后台白名单后重试",
  wechat_rate_limited: "公众号接口调用频率受限，请稍后重试",
  wechat_metrics_denied: "公众号接口权限不足，请在公众号后台确认接口权限",
  wechat_metrics_failed: "公众号接口调用失败，请稍后重试",
  wechat_comment_failed: "公众号留言接口调用失败，请稍后重试",
  wechat_comment_no_article:
    "还没有可定位的公众号文章，请先发布或手动关联文章后再检测留言能力",
};

export function wechatErrorText(err: unknown): string {
  if (err instanceof ApiError && ERROR_COPY[err.code]) return ERROR_COPY[err.code];
  return err instanceof Error && err.message ? err.message : "请求失败";
}

// 批量结果里只有错误码（没有异常对象）：已知码走同一份文案，未知码只给
// 通用提示，绝不把原始异常文本透给用户。
export function wechatErrorCodeText(code: string | null | undefined): string {
  if (!code) return "";
  return ERROR_COPY[code] ?? "公众号数据刷新失败，请稍后重试";
}
