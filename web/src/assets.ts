export interface Asset {
  id: string;
  kind: string;
  title: string;
  filename: string;
  mime: string;
  size: number;
  width: number | null;
  height: number | null;
  duration_ms: number | null;
  source: string;
  tags: string[];
  preview_url: string | null;
  thumb_url: string | null;
  created_at: string;
  updated_at: string;
}

export interface AssetList {
  items: Asset[];
  total: number;
  page: number;
  page_size: number;
}

export interface AssetUsage {
  total_size: number;
  count: number;
  by_kind: Record<string, number>;
}

export interface AssetContent {
  id: string;
  title: string;
  version: number;
}

export interface AssetRefUsage {
  contents: AssetContent[];
  brand_kit: Record<string, boolean>;
}

export interface BrandColor {
  name: string;
  hex: string;
}

export interface BrandFont {
  role: string;
  family: string;
  fallback?: string;
}

export interface BrandKit {
  logo_asset_id: string | null;
  qr_asset_id: string | null;
  colors: BrandColor[];
  fonts: BrandFont[];
  updated_by: string;
}

export interface PreviewUrls {
  urls: Record<string, string>;
}

export const ASSET_KIND_LABELS: Record<string, string> = {
  image: "图片",
  video: "视频",
  audio: "音频",
  doc: "文档",
};

export function assetRef(id: string): string {
  return `nm-asset:${id}`;
}

export function insertAssetRef(
  body: string,
  asset: Pick<Asset, "id" | "title">,
): string {
  const alt = asset.title.trim() || "素材";
  const ref = `![${alt}](${assetRef(asset.id)})`;
  if (!body.trim()) return ref;
  return `${body.replace(/\s+$/, "")}\n\n${ref}\n`;
}

const ASSET_REF_RE = /!\[[^\]]*\]\(\s*(nm-asset:[0-9a-fA-F-]{36})(?:\s+[^)]*)?\)/g;
const UUID_RE =
  /^nm-asset:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function parseAssetRefs(body: string): string[] {
  const refs: string[] = [];
  for (const match of body.matchAll(ASSET_REF_RE)) {
    const ref = match[1];
    if (UUID_RE.test(ref) && !refs.includes(ref)) refs.push(ref);
  }
  return refs;
}

export interface AssetFilters {
  kind?: string;
  tag?: string;
  q?: string;
  sort?: string;
  page?: number;
  pageSize?: number;
}

export function assetsQuery(filters: AssetFilters): string {
  const params = new URLSearchParams();
  if (filters.kind) params.set("kind", filters.kind);
  if (filters.tag?.trim()) params.set("tag", filters.tag.trim());
  if (filters.q?.trim()) params.set("q", filters.q.trim());
  params.set("sort", filters.sort || "created_desc");
  params.set("page", String(filters.page ?? 1));
  params.set("page_size", String(filters.pageSize ?? 24));
  return `/assets?${params.toString()}`;
}

export function formatAssetSize(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(1)} MB`;
}

// 签名预览 URL 来自后端且是 /api 相对路径；二维码要贴进公众号正文，必须是
// 绝对 http(s) 地址，否则 markdownToWechat 会省略二维码区块。任何解析失败
// 或被协议相对/非 http(s) 形式都返回空串，由调用方静默降级。
export function absoluteAssetUrl(relative: string, origin: string): string {
  const trimmed = (relative ?? "").trim();
  if (!trimmed || trimmed.startsWith("//")) return "";
  try {
    const resolved = new URL(trimmed, origin);
    return /^https?:$/i.test(resolved.protocol) ? resolved.href : "";
  } catch {
    return "";
  }
}
