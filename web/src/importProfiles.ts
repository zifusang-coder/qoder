export interface ImportProfile {
  id: string;
  name: string;
  platform: string;
  mappings: Record<string, string>;
  is_default: boolean;
  created_at: string | null;
}

export interface ImportPreview {
  rows_total: number;
  rows_valid: number;
  rows_invalid: number;
  errors: string[];
  sample: Record<string, string>[];
}

export const MAPPING_TARGETS = [
  "content_id",
  "external_id",
  "title",
  "captured_at",
  "views",
  "likes",
  "comments",
  "shares",
  "saves",
  "followers_delta",
] as const;

export type MappingTarget = (typeof MAPPING_TARGETS)[number];

const TARGET_LABELS: Record<MappingTarget, string> = {
  content_id: "内容 ID",
  external_id: "平台文章 ID",
  title: "标题",
  captured_at: "日期",
  views: "阅读",
  likes: "点赞",
  comments: "评论",
  shares: "转发",
  saves: "收藏",
  followers_delta: "涨粉",
};

const IDENTITY_TARGETS: MappingTarget[] = ["content_id", "external_id", "title"];

export function mappingTargetLabel(target: string): string {
  return TARGET_LABELS[target as MappingTarget] ?? target;
}

export function mappingIssue(mappings: Record<string, string>): string {
  const targets = Object.keys(mappings);
  if (targets.length === 0) return "映射不能为空";
  const unknown = targets.filter(
    (target) => !(MAPPING_TARGETS as readonly string[]).includes(target),
  );
  if (unknown.length > 0) return `不支持的映射目标：${unknown.join("、")}`;
  const columns = targets.map((target) => (mappings[target] ?? "").trim());
  if (columns.some((column) => column === "")) return "映射列名不能为空";
  if (new Set(columns).size !== columns.length) return "映射列名不能重复";
  if (!targets.includes("captured_at")) return "映射必须包含日期";
  if (!IDENTITY_TARGETS.some((target) => targets.includes(target))) {
    return "映射必须包含内容 ID、平台文章 ID 或标题之一";
  }
  return "";
}

export function previewHeadline(preview: ImportPreview): string {
  if (preview.rows_total === 0) return "CSV 没有数据行";
  return `共 ${preview.rows_total} 行，可导入 ${preview.rows_valid} 行，问题 ${preview.rows_invalid} 行`;
}

export function parseCsvHeader(text: string): string[] {
  const firstLine = (text.split(/\r?\n/, 1)[0] ?? "").replace(/^\uFEFF/, "");
  const cells: string[] = [];
  let current = "";
  let quoted = false;
  for (let index = 0; index < firstLine.length; index += 1) {
    const char = firstLine[index];
    if (quoted) {
      if (char === '"') {
        if (firstLine[index + 1] === '"') {
          current += '"';
          index += 1;
        } else {
          quoted = false;
        }
      } else {
        current += char;
      }
    } else if (char === '"') {
      quoted = true;
    } else if (char === ",") {
      cells.push(current.trim());
      current = "";
    } else {
      current += char;
    }
  }
  cells.push(current.trim());
  return cells.filter((cell) => cell !== "");
}
