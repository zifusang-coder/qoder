export interface Anchor {
  start: number;
  end: number;
  quote: string;
  prefix: string;
  suffix: string;
}

export type AnchorStatus = "exact" | "shifted" | "moved" | "lost";

export interface AnchorLocation {
  start: number | null;
  end: number | null;
  status: AnchorStatus;
}

export interface CommentItem {
  id: string;
  content_id: string;
  version: number;
  parent_id: string | null;
  body: string;
  anchor: Anchor | null;
  effective_anchor: { start: number; end: number } | null;
  anchor_status: AnchorStatus;
  author_name: string;
  is_guest: boolean;
  resolved_at: string | null;
  created_at: string;
}

export interface CommentList {
  items: CommentItem[];
}

export interface CommentThread {
  comment: CommentItem;
  replies: CommentItem[];
}

export interface ReviewShare {
  id: string;
  token: string;
  path: string;
  scope: string;
  expires_at: string;
  revoked_at: string | null;
  last_used_at: string | null;
  use_count: number;
  expired: boolean;
}

export interface ReviewShareList {
  items: ReviewShare[];
}

export interface ReviewShareCreated extends ReviewShare {}

export interface DiffSegment {
  op: "equal" | "insert" | "delete" | "replace";
  old_start: number;
  old_end: number;
  new_start: number;
  new_end: number;
  old_lines: string[];
  new_lines: string[];
}

export interface VersionDiff {
  a: number;
  b: number;
  segments: DiffSegment[];
}

export interface PublicReview {
  content_id: string;
  title: string;
  platform: string;
  version: number;
  body: string;
  comments: CommentList;
  files: Record<string, string>;
  can_comment: boolean;
  share_scope: string;
}

const LOST: AnchorLocation = { start: null, end: null, status: "lost" };

export function locateAnchor(
  body: string,
  anchor: Anchor | null,
): AnchorLocation {
  if (!anchor || !anchor.quote) return LOST;
  if (
    anchor.start >= 0 &&
    anchor.end > anchor.start &&
    anchor.end <= body.length &&
    body.slice(anchor.start, anchor.end) === anchor.quote
  ) {
    return { start: anchor.start, end: anchor.end, status: "exact" };
  }
  const center = anchor.start >= 0 ? anchor.start : 0;
  const windowStart = Math.max(0, center - 200);
  const windowEnd = Math.min(body.length, center + anchor.quote.length + 200);
  const shifted = body.indexOf(anchor.quote, windowStart);
  if (shifted !== -1 && shifted + anchor.quote.length <= windowEnd) {
    return {
      start: shifted,
      end: shifted + anchor.quote.length,
      status: "shifted",
    };
  }
  const first = body.indexOf(anchor.quote);
  const second = first === -1 ? -1 : body.indexOf(anchor.quote, first + 1);
  if (first !== -1 && second === -1) {
    return { start: first, end: first + anchor.quote.length, status: "moved" };
  }
  return LOST;
}

export function groupThreads(items: CommentItem[]): CommentThread[] {
  const threads = new Map<string, CommentThread>();
  for (const item of items) {
    if (item.parent_id === null) {
      threads.set(item.id, { comment: item, replies: [] });
    }
  }
  for (const item of items) {
    if (item.parent_id !== null) {
      threads.get(item.parent_id)?.replies.push(item);
    }
  }
  return Array.from(threads.values());
}

export function unresolvedCount(items: CommentItem[]): number {
  return items.filter(
    (item) => item.parent_id === null && item.resolved_at === null,
  ).length;
}

const IMAGE_RE = /!\[([^\]]*)\]\(\s*([^)\s]+)([^)]*)\)/g;

export function applyImageFiles(
  body: string,
  files: Record<string, string>,
): string {
  return body.replace(
    IMAGE_RE,
    (full, alt: string, src: string, tail: string) => {
      const url = files[src];
      return url ? `![${alt}](${url}${tail})` : full;
    },
  );
}

const STATUS_FLOW: Record<string, string[]> = {
  draft: ["in_review"],
  in_review: ["approved"],
  approved: ["in_review"],
};

export function nextStatuses(status: string): string[] {
  return STATUS_FLOW[status] ?? [];
}

const STATUS_ACTION_LABELS: Record<string, string> = {
  in_review: "提交审稿",
  approved: "标记通过",
};

export function statusActionLabel(from: string, to: string): string {
  if (from === "approved" && to === "in_review") return "退回";
  return STATUS_ACTION_LABELS[to] ?? to;
}

export interface DiffRow {
  kind: "equal" | "insert" | "delete";
  text: string;
  oldLine: number | null;
  newLine: number | null;
}

export function diffRows(segments: DiffSegment[]): DiffRow[] {
  const rows: DiffRow[] = [];
  for (const segment of segments) {
    if (segment.op === "equal") {
      segment.old_lines.forEach((text, index) => {
        rows.push({
          kind: "equal",
          text,
          oldLine: segment.old_start + index,
          newLine: segment.new_start + index,
        });
      });
    } else {
      segment.old_lines.forEach((text, index) => {
        rows.push({
          kind: "delete",
          text,
          oldLine: segment.old_start + index,
          newLine: null,
        });
      });
      segment.new_lines.forEach((text, index) => {
        rows.push({
          kind: "insert",
          text,
          oldLine: null,
          newLine: segment.new_start + index,
        });
      });
    }
  }
  return rows;
}
