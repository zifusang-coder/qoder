import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useEffect, useMemo, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { useAuth } from "../auth-context";
import { api } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import {
  STAGE_COLUMNS,
  STAGE_COLUMN_LABELS,
  detailNeedsPoll,
  failureColumn,
  stageCellClass,
  targetStage,
  taskStatusClass,
  taskStatusLabel,
  targetStatusLabel,
  type DistributionDetail,
  type DistributionList,
  type DistributionTargetIn,
  type StageColumn,
} from "../distribution";
import { formatTime } from "../schedule";
import {
  FALLBACK_PLATFORMS,
  accountsForPlatform,
  specFor,
  usePlatforms,
} from "../platforms";
import {
  errorText,
  jobStatusLabel,
  type Account,
  type AnalyticsOverview,
  type Content,
  type Project,
  type ProjectList,
} from "../types";

const PAGE_SIZE = 20;
const MAX_TARGETS = 10;
const POLL_MS = 5000;

type Notice = { kind: "ok" | "error"; text: string };

interface TargetRow {
  platform: string;
  account_id: string;
  mode: "draft" | "confirm";
}

function summaryText(summary: Record<string, number>): string {
  const parts = Object.entries(summary).filter(([, count]) => count > 0);
  if (parts.length === 0) return "";
  return parts
    .map(([status, count]) => `${targetStatusLabel(status)} ${count}`)
    .join(" · ");
}

export default function Distributions() {
  const qc = useQueryClient();
  const { canWrite } = useAuth();
  const [searchParams] = useSearchParams();
  const preselectedProject = searchParams.get("project_id") ?? "";
  const preselectedContent = searchParams.get("content_id") ?? "";

  const [projectId, setProjectId] = useState(preselectedProject);
  const [contentId, setContentId] = useState(preselectedContent);
  const [targets, setTargets] = useState<TargetRow[]>([
    { platform: "wechat", account_id: "", mode: "draft" },
  ]);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [offset, setOffset] = useState(0);
  const [openDetail, setOpenDetail] = useState("");
  const [cancelingId, setCancelingId] = useState("");

  const projects = useQuery({
    queryKey: ["projects"],
    queryFn: () => api<ProjectList>("/projects"),
  });

  const contents = useQuery({
    queryKey: ["contents", projectId],
    queryFn: () => api<Content[]>(`/projects/${projectId}/contents`),
    enabled: Boolean(projectId),
  });

  const accounts = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api<Account[]>("/accounts"),
  });
  const platforms = usePlatforms();
  const specs = platforms.data ?? FALLBACK_PLATFORMS;

  const list = useQuery({
    queryKey: ["distributions", offset],
    queryFn: () =>
      api<DistributionList>(`/distributions?limit=${PAGE_SIZE}&offset=${offset}`),
    refetchInterval: (query) =>
      query.state.data?.items.some(
        (item) => item.status === "running" || item.status === "draft",
      )
        ? POLL_MS
        : false,
  });

  const detail = useQuery({
    queryKey: ["distribution", openDetail],
    queryFn: () => api<DistributionDetail>(`/distributions/${openDetail}`),
    enabled: Boolean(openDetail),
    // succeeded 后仍有 awaiting_confirm 目标时继续轮询：发布页确认后，
    // 展开中的矩阵在一个轮询周期内收敛到 confirmed/published。
    refetchInterval: (query) =>
      query.state.data && detailNeedsPoll(query.state.data)
        ? POLL_MS
        : false,
  });

  // 数据回流列：展开详情时结合分析概览派生 has_data。
  const analytics = useQuery({
    queryKey: ["analytics"],
    queryFn: () => api<AnalyticsOverview>("/analytics"),
    enabled: Boolean(openDetail),
  });
  const analyticsKeys = useMemo(() => {
    const keys = new Set<string>();
    for (const item of analytics.data?.items ?? []) {
      if (item.has_data) keys.add(`${item.content_id}:${item.platform}`);
    }
    return keys;
  }, [analytics.data]);

  // 预选内容不在所选项目时以内容列表为准回填，避免空选择。
  useEffect(() => {
    if (!preselectedContent || !contents.isSuccess) return;
    if (contents.data.some((content) => content.id === preselectedContent)) return;
    setContentId(contents.data[0]?.id ?? "");
  }, [preselectedContent, contents.isSuccess, contents.data]);

  // 未带预选参数进入时默认选中第一个项目，减少一步操作。
  useEffect(() => {
    if (projectId || !projects.isSuccess) return;
    setProjectId(projects.data.items[0]?.id ?? "");
  }, [projectId, projects.isSuccess, projects.data]);

  const create = useMutation({
    mutationFn: (payload: {
      content_id: string;
      targets: DistributionTargetIn[];
    }) =>
      api<DistributionDetail>("/distributions", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: (task) => {
      qc.invalidateQueries({ queryKey: ["distributions"] });
      setNotice({
        kind: "ok",
        text: `已创建分发任务「${task.title || "未命名"}」，目标 ${task.targets.length} 个`,
      });
      setOpenDetail(task.id);
    },
    onError: (err) => setNotice({ kind: "error", text: errorText(err) }),
  });

  const cancel = useMutation({
    mutationFn: (taskId: string) =>
      api<DistributionDetail>(`/distributions/${taskId}/cancel`, {
        method: "POST",
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["distributions"] });
      qc.invalidateQueries({ queryKey: ["distribution"] });
      setCancelingId("");
    },
    onError: (err) => {
      setCancelingId("");
      setNotice({ kind: "error", text: errorText(err) });
    },
  });

  function selectProject(next: string) {
    setProjectId(next);
    setContentId("");
    setNotice(null);
  }

  function updateTarget(index: number, patch: Partial<TargetRow>) {
    setTargets((prev) =>
      prev.map((row, i) => (i === index ? { ...row, ...patch } : row)),
    );
  }

  function addTarget() {
    setTargets((prev) => [
      ...prev,
      { platform: "wechat", account_id: "", mode: "draft" },
    ]);
  }

  function removeTarget(index: number) {
    setTargets((prev) => prev.filter((_, i) => i !== index));
  }

  function submitCreate(event: FormEvent) {
    event.preventDefault();
    setNotice(null);
    if (!contentId) {
      setNotice({ kind: "error", text: "请选择要分发的内容" });
      return;
    }
    if (targets.some((row) => !row.account_id)) {
      setNotice({ kind: "error", text: "请为每个目标选择账号" });
      return;
    }
    create.mutate({
      content_id: contentId,
      targets: targets.map((row) => ({
        platform: row.platform,
        account_id: row.account_id,
        mode: row.mode,
      })),
    });
  }

  const total = list.data?.total ?? 0;
  const hasPrev = offset > 0;
  const hasNext = offset + PAGE_SIZE < total;
  const selectedContent = (contents.data ?? []).find(
    (content) => content.id === contentId,
  );

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">分发</h1>
        <p className="mt-1 text-sm text-ink-500">
          一份内容同时分发到多个平台账号，用进度矩阵跟踪每个目标的检查、草稿、审批与发布。
        </p>
        {!canWrite && (
          <p className="mt-1 text-xs text-ink-500">
            只读角色可以浏览分发进度；创建与取消需要编辑权限。
          </p>
        )}
      </div>

      {canWrite && (
        <form className="space-y-3 card p-5" onSubmit={submitCreate}>
          <h2 className="font-medium">创建分发</h2>
          <div className="grid gap-3 md:grid-cols-2">
            <label className="block space-y-1 text-sm text-ink-500">
              <span>项目</span>
              <select
                className="input text-ink-900"
                value={projectId}
                onChange={(e) => selectProject(e.target.value)}
                disabled={!projects.data || projects.data.items.length === 0}
              >
                {(projects.data?.items ?? []).map((project: Project) => (
                  <option key={project.id} value={project.id}>
                    {project.title}
                  </option>
                ))}
                {!projects.data?.items.length && (
                  <option value="">暂无项目</option>
                )}
              </select>
            </label>
            <label className="block space-y-1 text-sm text-ink-500">
              <span>内容（当前版本）</span>
              <select
                className="input text-ink-900"
                value={contentId}
                onChange={(e) => setContentId(e.target.value)}
                disabled={!contents.data || contents.data.length === 0}
              >
                {(contents.data ?? []).map((content) => (
                  <option key={content.id} value={content.id}>
                    {content.title || "未命名内容"}（v{content.current_version}）
                  </option>
                ))}
                {projectId && !contents.data?.length && (
                  <option value="">该项目还没有内容</option>
                )}
              </select>
            </label>
          </div>

          <div className="space-y-2">
            <span className="block text-sm text-ink-500">
              分发目标（最多 {MAX_TARGETS} 个）
            </span>
            {targets.map((row, index) => {
              const platformAccounts = accountsForPlatform(
                accounts.data ?? [],
                row.platform,
              );
              return (
                <div
                  key={index}
                  className="flex flex-wrap items-center gap-2 rounded border border-line bg-white p-2"
                >
                  <select
                    className="input w-32 text-sm text-ink-900"
                    aria-label="平台"
                    value={row.platform}
                    onChange={(e) =>
                      updateTarget(index, {
                        platform: e.target.value,
                        account_id: "",
                      })
                    }
                  >
                    {specs.map((spec) => (
                      <option key={spec.key} value={spec.key}>
                        {spec.label}
                      </option>
                    ))}
                  </select>
                  <select
                    className="input flex-1 text-sm text-ink-900"
                    aria-label="账号"
                    value={row.account_id}
                    onChange={(e) =>
                      updateTarget(index, { account_id: e.target.value })
                    }
                    disabled={platformAccounts.length === 0}
                  >
                    {platformAccounts.length === 0 && (
                      <option value="">
                        {accounts.isSuccess
                          ? "暂无可用账号"
                          : "账号加载中…"}
                      </option>
                    )}
                    {platformAccounts.map((account) => (
                      <option key={account.id} value={account.id}>
                        {account.name}
                      </option>
                    ))}
                  </select>
                  <select
                    className="input w-28 text-sm text-ink-900"
                    aria-label="模式"
                    value={row.mode}
                    onChange={(e) =>
                      updateTarget(index, {
                        mode: e.target.value as "draft" | "confirm",
                      })
                    }
                  >
                    <option value="draft">存草稿</option>
                    <option value="confirm">确认发布</option>
                  </select>
                  <button
                    type="button"
                    className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                    disabled={targets.length <= 1}
                    onClick={() => removeTarget(index)}
                  >
                    移除
                  </button>
                </div>
              );
            })}
            <button
              type="button"
              className="rounded border border-line px-3 py-1.5 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700 disabled:opacity-50"
              disabled={targets.length >= MAX_TARGETS}
              onClick={addTarget}
            >
              添加目标
            </button>
          </div>

          <p className="text-xs text-ink-500">
            浏览器平台发布后会停在「等待确认」，到发布页人工确认完成发布。
            单个目标数上限 {MAX_TARGETS} 个。
          </p>

          {selectedContent?.current_version === 0 && (
            <p className="text-sm text-honey-600">
              所选内容还没有版本，无法分发。
            </p>
          )}
          {notice && (
            <p
              className={
                notice.kind === "ok"
                  ? "text-sm text-brand-600"
                  : "text-sm text-coral-600"
              }
            >
              {notice.text}
            </p>
          )}
          <button
            className="btn-primary"
            disabled={
              create.isPending ||
              !contentId ||
              targets.length === 0 ||
              selectedContent?.current_version === 0
            }
          >
            {create.isPending ? "创建中…" : "创建分发任务"}
          </button>
        </form>
      )}

      <section className="space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-medium">分发任务</h2>
          <span className="text-xs text-ink-500">共 {total} 个</span>
        </div>
        {list.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
        {list.isError && <InlineError>{errorText(list.error)}</InlineError>}
        {list.isSuccess && list.data.items.length === 0 && (
          <EmptyState
            title="还没有分发任务"
            hint="在上方选择内容与多个平台账号，创建后可在矩阵里跟踪每个目标的进度。"
          />
        )}
        {list.data?.items.map((task) => {
          const running = task.status === "running" || task.status === "draft";
          const expanded = openDetail === task.id;
          return (
            <article key={task.id} className="card p-5">
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h3 className="flex flex-wrap items-center gap-2 font-medium">
                    {task.title || "未命名内容"}
                    <span className={`badge ${taskStatusClass(task.status)}`}>
                      {taskStatusLabel(task.status)}
                    </span>
                  </h3>
                  <p className="mt-1 text-xs text-ink-500">
                    v{task.content_version} · {formatTime(task.created_at)} ·{" "}
                    {summaryText(task.summary) || "目标"}
                  </p>
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  <button
                    type="button"
                    className="rounded border border-line px-4 py-2 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700"
                    aria-expanded={expanded}
                    onClick={() => setOpenDetail(expanded ? "" : task.id)}
                  >
                    {expanded ? "收起进度" : "进度"}
                  </button>
                  {canWrite &&
                    running &&
                    (cancelingId === task.id ? (
                      <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600">
                        只取消未开跑的目标
                        <button
                          type="button"
                          className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                          disabled={cancel.isPending}
                          onClick={() => cancel.mutate(task.id)}
                        >
                          {cancel.isPending ? "取消中…" : "确认取消"}
                        </button>
                        <button
                          type="button"
                          className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                          onClick={() => setCancelingId("")}
                        >
                          返回
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="rounded border border-coral-100 px-4 py-2 text-sm text-coral-600 hover:border-coral-600 disabled:opacity-50"
                        onClick={() => setCancelingId(task.id)}
                      >
                        取消任务
                      </button>
                    ))}
                </div>
              </div>

              {expanded && (
                <div className="mt-4 space-y-3 border-t border-line pt-3">
                  {detail.isLoading && (
                    <p className="text-sm text-ink-500">加载进度矩阵…</p>
                  )}
                  {detail.isError && (
                    <InlineError>{errorText(detail.error)}</InlineError>
                  )}
                  {detail.data?.id === task.id && (
                    <div className="overflow-x-auto">
                      <table className="w-full min-w-160 border-separate border-spacing-y-1 text-sm">
                        <thead>
                          <tr className="text-xs text-ink-500">
                            <th className="px-2 py-1 text-left font-medium">
                              目标
                            </th>
                            {STAGE_COLUMNS.map((column) => (
                              <th
                                key={column}
                                className="px-2 py-1 text-center font-medium"
                              >
                                {STAGE_COLUMN_LABELS[column]}
                              </th>
                            ))}
                          </tr>
                        </thead>
                        <tbody>
                          {detail.data.targets.map((target) => {
                            const stage = target.job
                              ? targetStage({
                                  status: target.job.status,
                                  has_data: analyticsKeys.has(
                                    `${task.content_id}:${target.platform}`,
                                  ),
                                  bot_state: target.job.bot_state,
                                })
                              : "draft";
                            const failedAt = target.job
                              ? failureColumn(target.job.status)
                              : "published";
                            return (
                              <tr
                                key={target.job_id}
                                className="rounded bg-brand-50/40"
                              >
                                <td className="px-2 py-1.5">
                                  <span className="font-medium text-ink-700">
                                    {target.platform_label}
                                  </span>
                                  <span className="ml-2 text-ink-500">
                                    {target.account?.name ?? target.account_id}
                                  </span>
                                </td>
                                {STAGE_COLUMNS.map((column: StageColumn) => {
                                  const awaiting =
                                    column === "published" &&
                                    stage === "awaiting_confirm";
                                  return (
                                    <td
                                      key={column}
                                      className="px-2 py-1.5 text-center"
                                    >
                                      <i
                                        title={
                                          awaiting
                                            ? "待确认"
                                            : STAGE_COLUMN_LABELS[column]
                                        }
                                        className={`inline-block h-2.5 w-2.5 rounded-full ${stageCellClass(column, stage, failedAt)}`}
                                      />
                                      {awaiting && (
                                        <span className="ml-1 align-middle text-xs text-honey-700">
                                          待确认
                                        </span>
                                      )}
                                    </td>
                                  );
                                })}
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  )}
                  {detail.data?.id === task.id && (
                    <ul className="space-y-1">
                      {detail.data.targets.map((target) => {
                        const job = target.job;
                        return (
                          <li
                            key={`${target.job_id}-info`}
                            className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-500"
                          >
                            <span className="font-medium text-ink-700">
                              {target.platform_label} ·{" "}
                              {target.account?.name ?? "未知账号"}
                            </span>
                            <span>{targetStatusLabel(target.status)}</span>
                            {job &&
                              (job.bot_state === "awaiting_confirm" ? (
                                <span className="text-honey-700">
                                  待确认（平台草稿箱）
                                </span>
                              ) : (
                                <span>{jobStatusLabel(job.status)}</span>
                              ))}
                            {job?.bot_state === "awaiting_confirm" && (
                              <Link
                                className="text-brand-700 hover:underline"
                                to="/publish"
                              >
                                待人工确认，去发布页确认
                              </Link>
                            )}
                            {job?.external_url && (
                              <a
                                className="text-brand-700 hover:underline"
                                href={job.external_url}
                                target="_blank"
                                rel="noreferrer"
                              >
                                查看已发布内容
                              </a>
                            )}
                            {target.error_code && (
                              <span className="text-coral-600">
                                {target.error_code}
                              </span>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              )}
            </article>
          );
        })}
        {total > PAGE_SIZE && (
          <div className="flex items-center justify-between text-xs text-ink-500">
            <button
              type="button"
              className="rounded border border-line px-3 py-1.5 disabled:opacity-50"
              disabled={!hasPrev}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              上一页
            </button>
            <span>
              共 {total} 条，当前 {offset + 1}–
              {Math.min(offset + PAGE_SIZE, total)}
            </span>
            <button
              type="button"
              className="rounded border border-line px-3 py-1.5 disabled:opacity-50"
              disabled={!hasNext}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              下一页
            </button>
          </div>
        )}
      </section>
    </div>
  );
}
