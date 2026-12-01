/** 分发进度矩阵的类型与纯函数：阶段推导、矩阵列元数据与单元格配色。 */

export type StageColumn = "checks" | "draft" | "review" | "published" | "data";

export const STAGE_COLUMNS: StageColumn[] = [
  "checks",
  "draft",
  "review",
  "published",
  "data",
];

export const STAGE_COLUMN_LABELS: Record<StageColumn, string> = {
  checks: "检查",
  draft: "草稿",
  review: "审批",
  published: "发布",
  data: "数据",
};

/** 待确认中间态：浏览器平台停在平台草稿箱等待人工确认发布。 */
export type MatrixStage =
  | StageColumn
  | "failed"
  | "cancelled"
  | "awaiting_confirm";

export const CELL_DONE = "bg-mint-600";
export const CELL_ACTIVE = "bg-brand-500";
export const CELL_FAILED = "bg-coral-500";
export const CELL_PENDING = "bg-ink-300";
export const CELL_AWAIT = "bg-honey-600";

export interface StageJob {
  status: string;
  /** 数据回流是否已到（用于把 published 升级为 data 阶段）。 */
  has_data?: boolean;
  /** 浏览器平台 bot 状态：awaiting_confirm 表示仅进平台草稿箱待人工确认。 */
  bot_state?: string;
}

/** job 状态链 → 进度矩阵阶段；未知状态与后端一致回落为 checks。 */
export function targetStage(job: StageJob): MatrixStage {
  switch (job.status) {
    case "draft":
      return "draft";
    case "prechecking":
      return "checks";
    case "precheck_failed":
    case "publish_failed":
    case "export_failed":
      return "failed";
    case "awaiting_review":
    case "approved":
      return "review";
    case "published":
    case "exported":
      if (job.bot_state === "awaiting_confirm") return "awaiting_confirm";
      return job.has_data ? "data" : "published";
    case "publishing":
    case "exporting":
      return "published";
    case "cancelled":
      return "cancelled";
    default:
      return "checks";
  }
}

/** 失败发生在哪一列：检查失败在检查列，发布/导出失败在发布列。 */
export function failureColumn(status: string): StageColumn {
  return status === "precheck_failed" ? "checks" : "published";
}

/** 阶段自身的配色：进行中 active、终态 done、待确认 honey、失败 coral、取消灰。 */
export function matrixCellClass(stage: MatrixStage): string {
  if (stage === "failed") return CELL_FAILED;
  if (stage === "cancelled") return CELL_PENDING;
  if (stage === "awaiting_confirm") return CELL_AWAIT;
  if (stage === "published" || stage === "data") return CELL_DONE;
  return CELL_ACTIVE;
}

/** 单元格配色：已过列 done、当前列按阶段、未到列 pending、取消全灰。 */
export function stageCellClass(
  cell: StageColumn,
  stage: MatrixStage,
  failedAt: StageColumn = "published",
): string {
  if (stage === "cancelled") return CELL_PENDING;
  const current =
    stage === "failed"
      ? failedAt
      : stage === "awaiting_confirm"
        ? "published"
        : stage;
  const diff = STAGE_COLUMNS.indexOf(current) - STAGE_COLUMNS.indexOf(cell);
  if (diff > 0) return CELL_DONE;
  if (diff === 0) return matrixCellClass(stage);
  return CELL_PENDING;
}

export interface DistributionTargetOut {
  platform: string;
  account_id: string;
  job_id: string;
  status: string;
  error_code: string;
}

export interface DistributionListItem {
  id: string;
  content_id: string;
  content_version: number;
  title: string;
  status: string;
  summary: Record<string, number>;
  created_by: string;
  created_at: string;
  targets: DistributionTargetOut[];
}

export interface DistributionList {
  items: DistributionListItem[];
  total: number;
}

export interface TargetJob {
  id: string;
  status: string;
  stage: string;
  checks: Record<string, unknown>;
  bot_state: string;
  bot_screenshot: string;
  error: string;
  attempts: number;
  scheduled_at: string | null;
  published_at: string | null;
  external_id: string;
  external_url: string;
}

export interface DistributionTargetDetail {
  platform: string;
  platform_label: string;
  account_id: string;
  account: { id: string; name: string } | null;
  job_id: string;
  status: string;
  stage: string;
  error_code: string;
  job: TargetJob | null;
}

export interface DistributionDetail extends DistributionListItem {
  targets: DistributionTargetDetail[];
}

/**
 * 明细是否还需要轮询：任务进行中，或浏览器目标仍停在待人工确认。
 * 任务即便已 succeeded，awaiting_confirm 目标在发布页确认后状态会变，
 * 展开中的矩阵需要继续刷新才能在一个轮询周期内收敛。
 */
export function detailNeedsPoll(detail: DistributionDetail): boolean {
  if (detail.status === "running" || detail.status === "draft") return true;
  return detail.targets.some(
    (target) => target.job?.bot_state === "awaiting_confirm",
  );
}

export interface DistributionTargetIn {
  platform: string;
  account_id: string;
  mode: "draft" | "confirm";
}

const TASK_STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  running: "进行中",
  succeeded: "已完成",
  partial: "部分完成",
  failed: "失败",
  cancelled: "已取消",
};

export function taskStatusLabel(status: string): string {
  return TASK_STATUS_LABELS[status] ?? status;
}

export function taskStatusClass(status: string): string {
  if (status === "succeeded") return "bg-mint-100 text-mint-700";
  if (status === "running") return "bg-brand-100 text-brand-700";
  if (status === "failed") return "bg-coral-100 text-coral-600";
  if (status === "partial") return "bg-honey-100 text-honey-700";
  if (status === "cancelled") return "bg-brand-50 text-ink-500";
  return "bg-honey-100 text-honey-700";
}

const TARGET_STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  precheck_failed: "检查未通过",
  running: "进行中",
  published: "已发布",
  failed: "失败",
  cancelled: "已取消",
};

export function targetStatusLabel(status: string): string {
  return TARGET_STATUS_LABELS[status] ?? status;
}
