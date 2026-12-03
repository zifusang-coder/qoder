import { canWrite, isAdmin, type Me, type Role } from "./auth";

/**
 * 整条运行可能出现的状态；接口返回的是裸字符串，因此各标签函数都接受
 * `string` 并在遇到未知值时回退到原值。
 */
export type AgentStatus =
  | "queued"
  | "running"
  | "waiting_approval"
  | "succeeded"
  | "failed"
  | "cancelled";

export interface AgentApproval {
  id: string;
  run_id: string;
  step_id: string;
  tool_name: string;
  risk: string;
  payload: Record<string, unknown>;
  status: string;
  note: string;
  expires_at: string | null;
  decided_at: string | null;
}

export interface AgentStep {
  step_index: number;
  kind: string;
  tool_name: string;
  status: string;
  input: Record<string, unknown>;
  output: Record<string, unknown>;
  error: string;
  duration_ms: number;
  started_at: string | null;
  finished_at: string | null;
}

/** 与后端 `RunOut` 对齐；`result.artifacts` 可能缺省，读取时要判空。 */
export interface AgentRun {
  id: string;
  user_id: string;
  goal: string;
  mode: string;
  status: string;
  plan: Record<string, unknown>;
  result_text: string;
  result: Record<string, unknown>;
  error_code: string;
  error_message: string;
  budget: Record<string, number>;
  /**
   * 新运行只有 `{}`；后端可能回传数字字符串，读取时统一走 `Number`。
   * `tool_calls` / `elapsed_ms` / `paused_ms` 由运行时写入，用于预算条。
   */
  usage: Partial<
    Record<
      | "prompt_tokens"
      | "completion_tokens"
      | "steps"
      | "tool_calls"
      | "elapsed_ms"
      | "paused_ms",
      number
    >
  >;
  /** 后端 `RunOut` 目前不序列化该字段，因此线上可能缺省。 */
  step_count?: number;
  /** 团队子运行携带的角色；单 Agent 运行缺省。 */
  role?: string;
  /** 团队子运行指向父运行 id；单 Agent 运行为 null 或缺省。 */
  parent_run_id?: string | null;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  pending_approval: AgentApproval | null;
}

export interface AgentRunDetail extends AgentRun {
  steps: AgentStep[];
}

export interface StepGroup {
  llm: AgentStep | null;
  actions: AgentStep[];
}

export interface Artifact {
  type?: string;
  id?: string;
  title?: string;
}

const STATUS_LABELS: Record<string, string> = {
  queued: "排队中",
  running: "执行中",
  waiting_approval: "待确认",
  succeeded: "已完成",
  failed: "失败",
  cancelled: "已取消",
};

const STEP_STATUS_LABELS: Record<string, string> = {
  running: "执行中",
  ok: "成功",
  error: "出错",
  denied: "被拒绝",
  skipped: "已跳过",
  interrupted: "已中断",
};

const STEP_KIND_LABELS: Record<string, string> = {
  llm: "规划",
  tool: "工具",
  approval: "审批",
  note: "备注",
  final: "结论",
};

const ARTIFACT_LABELS: Record<string, string> = {
  project: "项目",
  content: "内容",
  media_job: "媒体任务",
  publish_job: "发布任务",
  profile: "画像",
  skill: "技能",
};

export function agentStatusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status;
}

export function stepStatusLabel(status: string): string {
  return STEP_STATUS_LABELS[status] ?? status;
}

export function stepKindLabel(kind: string): string {
  return STEP_KIND_LABELS[kind] ?? kind;
}

export function isRunActive(status: string): boolean {
  return status === "queued" || status === "running";
}

export function isRunTerminal(status: string): boolean {
  return status === "succeeded" || status === "failed" || status === "cancelled";
}

/** 把步骤按「一次模型调用 + 它触发的动作」分组，顺序与输入一致。 */
export function groupSteps(steps: AgentStep[]): StepGroup[] {
  const groups: StepGroup[] = [];
  for (const step of steps) {
    if (step.kind === "llm") {
      groups.push({ llm: step, actions: [] });
      continue;
    }
    if (groups.length === 0) {
      groups.push({ llm: null, actions: [] });
    }
    groups[groups.length - 1].actions.push(step);
  }
  return groups;
}

export function canCreateRun(role: Role): boolean {
  return canWrite(role);
}

/** 审批只能由非发起人的管理员以上角色决定。 */
export function canDecideApproval(
  run: Pick<AgentRun, "status" | "user_id">,
  viewer: Pick<Me, "id" | "role">,
): boolean {
  return (
    run.status === "waiting_approval" &&
    isAdmin(viewer.role) &&
    viewer.id !== run.user_id
  );
}

/**
 * 只有发起人本人（且具备写权限）能取消活跃运行。后端对管理员取消他人的
 * 运行返回 403，所以这里不再给管理员额外开绿灯。
 */
export function canCancelRun(
  run: Pick<AgentRun, "status" | "user_id">,
  viewer: Pick<Me, "id" | "role">,
): boolean {
  const live =
    run.status === "queued" ||
    run.status === "running" ||
    run.status === "waiting_approval";
  return live && viewer.id === run.user_id && canWrite(viewer.role);
}

export function canRetryRun(status: string, role: Role): boolean {
  return canWrite(role) && (status === "failed" || status === "cancelled");
}

/**
 * 与 DELETE /agent/runs/{id} 一致：只有已结束的运行可删，且仅限创建人
 * 本人或管理员以上角色。
 */
export function canDeleteRun(
  run: Pick<AgentRun, "status" | "user_id">,
  viewer: Pick<Me, "id" | "role">,
): boolean {
  return (
    isRunTerminal(run.status) &&
    (viewer.id === run.user_id || isAdmin(viewer.role))
  );
}

/** 可批量勾选的运行：与单条删除同一规则。 */
export function deletableRunIds(
  runs: Pick<AgentRun, "id" | "status" | "user_id">[],
  viewer: Pick<Me, "id" | "role"> | null,
): string[] {
  if (!viewer) return [];
  return runs.filter((run) => canDeleteRun(run, viewer)).map((run) => run.id);
}

export interface BatchDeleteResult {
  deleted: string[];
  failed: { id: string; reason: string }[];
}

export const BATCH_DELETE_FAILURE_LABELS: Record<string, string> = {
  forbidden: "无权限",
  agent_run_active: "运行尚未结束",
  not_found: "不存在",
};

/** 批量删除结果的一行提示，合并相同失败原因。 */
export function batchDeleteSummary(result: BatchDeleteResult): string {
  if (result.failed.length === 0) {
    return `已删除 ${result.deleted.length} 条`;
  }
  const reasons = Array.from(
    new Set(
      result.failed.map(
        (item) => BATCH_DELETE_FAILURE_LABELS[item.reason] ?? item.reason,
      ),
    ),
  );
  return `已删除 ${result.deleted.length} 条，${result.failed.length} 条未删除（${reasons.join("、")}）`;
}

export function usageTokens(
  usage: Partial<Record<"prompt_tokens" | "completion_tokens" | "steps", number>>,
): number {
  return (Number(usage.prompt_tokens) || 0) + (Number(usage.completion_tokens) || 0);
}

export function budgetPercent(used: number, max: number): number {
  if (!Number.isFinite(used) || !Number.isFinite(max) || max <= 0) return 0;
  const raw = Math.round((used / max) * 100);
  return Math.min(100, Math.max(0, raw));
}

/** 运行时长的短标签；未开始的运行返回空串。 */
export function formatElapsed(
  startedAt: string | null,
  finishedAt: string | null,
  now: number = Date.now(),
): string {
  if (!startedAt) return "";
  const start = Date.parse(startedAt);
  if (Number.isNaN(start)) return "";
  const end = finishedAt ? Date.parse(finishedAt) : now;
  if (Number.isNaN(end)) return "";
  const seconds = Math.max(0, Math.floor((end - start) / 1000));
  if (seconds < 60) return `${seconds}s`;
  if (seconds < 3600) {
    return `${Math.floor(seconds / 60)}m${seconds % 60}s`;
  }
  return `${Math.floor(seconds / 3600)}h${Math.floor((seconds % 3600) / 60)}m`;
}

export function artifactLabel(type: string): string {
  return ARTIFACT_LABELS[type] ?? (type || "产物");
}

/**
 * 产物跳转地址：只有项目 id 能命中项目详情路由，内容 id 不是项目 id，
 * 因此内容回项目列表；画像、发布各回自己的列表页。
 */
export function artifactLink(artifact: Artifact): string {
  if (artifact.type === "project" && artifact.id) {
    return `/projects/${encodeURIComponent(artifact.id)}`;
  }
  if (artifact.type === "profile") return "/profiles";
  if (artifact.type === "publish_job") return "/publish";
  return "/projects";
}

/** 取第一行非空文本；按码点截断，避免把 emoji 从代理对中间切开。 */
export function firstLine(text: string, limit = 60): string {
  if (!(limit > 0)) return "";
  const line =
    (text ?? "")
      .split("\n")
      .map((part) => part.trim())
      .find(Boolean) ?? "";
  const chars = Array.from(line);
  const max = Math.floor(limit);
  return chars.length > max ? `${chars.slice(0, max).join("")}…` : line;
}
