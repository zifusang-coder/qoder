import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../auth-context";
import { ApiError, api } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import PlatformPreview from "../components/PlatformPreview";
import { coverButtonDisabled, isMediaJobActive } from "../media";
import {
  FALLBACK_PLATFORMS,
  capabilityFor,
  specFor,
  usePlatforms,
} from "../platforms";
import {
  needsBodyFetch,
  previewBodyText,
  resolvePreviewBody,
  type PreviewBody,
} from "../publishPreview";
import type { PreviewUrls } from "../assets";
import { formatTime, toDatetimeLocal, toScheduledAt } from "../schedule";
import { slotSuggestions } from "../slots";
import {
  actionFor,
  canCancel,
  canReject,
  canReschedule,
  contentKindLabel,
  errorText,
  jobStatusLabel,
  platformLabel,
  type Account,
  type ImagegenStatus,
  type Job,
  type JobActionKind,
  type JobList,
  type MediaJob,
  type PrecheckResult,
  type VersionList,
} from "../types";
import { BUILTIN_THEMES, resolveTokens, type PartialThemeTokens } from "../wechatThemes";

type JobAction = { job: Job; action: JobActionKind; note?: string };

type ActionResult = {
  action: JobActionKind;
  passed?: boolean;
  status?: string;
};

type Feedback = { jobId: string; kind: "ok" | "warn" | "error"; text: string };

interface CustomWechatTheme {
  id: string;
  name: string;
  tokens: Record<string, string>;
}

// 一键草稿的主题选择值：builtin:* 走默认主题（theme_id=null），custom:* 传主题 ID。
function draftThemeId(themeKey: string): string | null {
  return themeKey.startsWith("custom:") ? themeKey.slice("custom:".length) : null;
}

function successText(result: ActionResult): string {
  switch (result.action) {
    case "precheck":
      return result.passed
        ? "检查通过，已进入人工审核"
        : "检查未通过，请修改内容后重试";
    case "approve":
      return "已通过人工审核";
    case "execute":
      return "已提交到平台，请在平台后台确认";
    case "export":
      return "已导出素材包";
    case "reject":
      return "已驳回，任务回到草稿";
    case "cancel":
      return "已取消任务";
    case "retry":
      return "已重置为待执行，请重新执行发布";
    case "retry_export":
      return result.status === "exported"
        ? "已重新导出素材包"
        : "已重新提交导出";
  }
}

function issueLevelLabel(level: string): string {
  if (level === "error") return "错误";
  if (level === "warn") return "警告";
  return level;
}

function slotChipClass(recommended: boolean, selected: boolean): string {
  if (selected) return "border-brand-600 bg-brand-100 text-brand-700 font-medium";
  if (recommended) return "border-brand-200 bg-brand-50 text-brand-700";
  return "border-line bg-white text-ink-700 hover:border-brand-200";
}

// 生成封面按钮的媒体任务状态文案（终态 failed 附带错误码与信息）。
function coverJobStatusText(job: MediaJob): string {
  switch (job.status) {
    case "queued":
      return "封面排队中";
    case "running":
      return "封面生成中…";
    case "succeeded":
      return "封面已生成并挂到内容";
    default: {
      const reason = [job.error_code, job.error_message]
        .filter(Boolean)
        .join("：");
      return `封面生成失败${reason ? `：${reason}` : ""}`;
    }
  }
}

export default function Publish() {
  const qc = useQueryClient();
  const { canWrite, isAdmin } = useAuth();
  const [feedback, setFeedback] = useState<Feedback | null>(null);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [scheduleOpen, setScheduleOpen] = useState("");
  const [scheduleDraft, setScheduleDraft] = useState("");
  const [previewOpen, setPreviewOpen] = useState("");
  const [previewBodies, setPreviewBodies] = useState<
    Record<string, PreviewBody>
  >({});
  const [cancelingId, setCancelingId] = useState("");
  const [confirmDeleteJob, setConfirmDeleteJob] = useState("");
  const [draftThemes, setDraftThemes] = useState<Record<string, string>>({});
  // 发布任务 id → 另存主题的内联表单（名称草稿）。
  const [themeSaveJob, setThemeSaveJob] = useState("");
  const [themeSaveName, setThemeSaveName] = useState("");
  // 发布任务 id → 生成封面返回的媒体任务（含轮询后的最新状态）。
  const [coverJobs, setCoverJobs] = useState<Record<string, MediaJob>>({});
  const quickSlots = slotSuggestions(new Date()).slice(0, 6);

  const jobs = useQuery({
    queryKey: ["jobs"],
    queryFn: () => api<JobList>("/publish/jobs"),
  });
  const platforms = usePlatforms();
  const platformSpecs = platforms.data ?? FALLBACK_PLATFORMS;
  const accounts = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api<Account[]>("/accounts"),
  });
  const accountNames = new Map(
    (accounts.data ?? []).map((account) => [account.id, account.name]),
  );
  // 仅在有公众号任务且可编辑时才拉租户主题列表，失败时回落为空（仅少几个选项）。
  const wechatThemes = useQuery({
    queryKey: ["wechat-themes"],
    queryFn: () => api<CustomWechatTheme[]>("/wechat-themes"),
    enabled:
      canWrite &&
      (jobs.data?.items ?? []).some((job) => job.platform === "wechat"),
  });
  // 图像模型配置状态：未配置时禁用「生成封面」。
  const imagegen = useQuery({
    queryKey: ["imagegen"],
    queryFn: () => api<ImagegenStatus>("/settings/imagegen"),
    enabled:
      canWrite &&
      (jobs.data?.items ?? []).some((job) => job.platform === "wechat"),
  });

  // 把当前任务选中的内置/自定义主题解析成完整 token，供「另存为主题」。
  function themeTokens(themeKey: string): PartialThemeTokens | undefined {
    if (themeKey.startsWith("custom:")) {
      const found = (wechatThemes.data ?? []).find(
        (theme) => `custom:${theme.id}` === themeKey,
      );
      return found?.tokens as PartialThemeTokens | undefined;
    }
    return BUILTIN_THEMES.find((theme) => `builtin:${theme.key}` === themeKey)
      ?.tokens;
  }

  const act = useMutation({
    mutationFn: async ({
      job,
      action,
      note,
    }: JobAction): Promise<ActionResult> => {
      if (action === "precheck") {
        const result = await api<PrecheckResult>(
          `/publish/jobs/${job.id}/precheck`,
          { method: "POST" },
        );
        return { action, passed: result.passed };
      }
      if (action === "retry_export") {
        await api<Job>(`/publish/jobs/${job.id}/actions`, {
          method: "POST",
          body: JSON.stringify({ action: "retry", note: note ?? "" }),
        });
        const exported = await api<Job>(`/publish/jobs/${job.id}/export`, {
          method: "POST",
        });
        return { action, status: exported.status };
      }
      if (
        action === "approve" ||
        action === "reject" ||
        action === "cancel" ||
        action === "retry"
      ) {
        const updated = await api<Job>(`/publish/jobs/${job.id}/actions`, {
          method: "POST",
          body: JSON.stringify({ action, note: note ?? "" }),
        });
        return { action, status: updated.status };
      }
      const updated = await api<Job>(`/publish/jobs/${job.id}/${action}`, {
        method: "POST",
      });
      return { action, status: updated.status };
    },
    onSuccess: (result, variables) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      setCancelingId("");
      setFeedback({
        jobId: variables.job.id,
        kind: result.action === "precheck" && !result.passed ? "warn" : "ok",
        text: successText(result),
      });
    },
    onError: (err, variables) => {
      setCancelingId("");
      setFeedback({
        jobId: variables.job.id,
        kind: "error",
        text: errorText(err),
      });
    },
  });

  const reschedule = useMutation({
    mutationFn: ({
      job,
      scheduledAt,
    }: {
      job: Job;
      scheduledAt: string | null;
    }) =>
      api<Job>(`/publish/jobs/${job.id}/schedule`, {
        method: "PATCH",
        body: JSON.stringify({ scheduled_at: scheduledAt }),
      }),
    onSuccess: (job, variables) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      setScheduleOpen("");
      setFeedback({
        jobId: variables.job.id,
        kind: "ok",
        text: variables.scheduledAt
          ? `已设置定时：${formatTime(job.scheduled_at)}`
          : "已清除定时",
      });
    },
    onError: (err, variables) => {
      setFeedback({
        jobId: variables.job.id,
        kind: "error",
        text: errorText(err),
      });
    },
  });

  const deleteContent = useMutation({
    // 删除文章会级联清掉它在此页的全部发布任务与事件。
    mutationFn: ({ contentId }: { contentId: string; jobId: string }) =>
      api<void>(`/contents/${contentId}`, { method: "DELETE" }),
    onSuccess: (_data, variables) => {
      setConfirmDeleteJob("");
      setFeedback({
        jobId: variables.jobId,
        kind: "ok",
        text: "已删除文章及其全部发布任务",
      });
      void qc.invalidateQueries({ queryKey: ["jobs"] });
    },
    onError: (err, variables) => {
      setFeedback({
        jobId: variables.jobId,
        kind: "error",
        text: errorText(err),
      });
    },
  });

  const createDraft = useMutation({
    mutationFn: ({ job, themeId }: { job: Job; themeId: string | null }) =>
      api<Job>(`/publish/jobs/${job.id}/wechat-draft`, {
        method: "POST",
        body: JSON.stringify({ theme_id: themeId }),
      }),
    onSuccess: (updated, variables) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      setFeedback({
        jobId: variables.job.id,
        kind: "ok",
        text: updated.external_id
          ? `已生成公众号草稿，媒体 ID：${updated.external_id}`
          : "已生成公众号草稿",
      });
    },
    onError: (err, variables) => {
      setFeedback({
        jobId: variables.job.id,
        kind: "error",
        text: errorText(err),
      });
    },
  });

  const saveTheme = useMutation({
    mutationFn: ({
      job,
      name,
      tokens,
    }: {
      job: Job;
      name: string;
      tokens: Record<string, string>;
    }) =>
      api<CustomWechatTheme>("/wechat-themes", {
        method: "POST",
        body: JSON.stringify({ name, tokens }),
      }),
    onSuccess: (_theme, { job, name }) => {
      qc.invalidateQueries({ queryKey: ["wechat-themes"] });
      setThemeSaveJob("");
      setThemeSaveName("");
      setFeedback({
        jobId: job.id,
        kind: "ok",
        text: `已保存为主题「${name}」`,
      });
    },
    onError: (err, { job }) => {
      setFeedback({
        jobId: job.id,
        kind: "error",
        text:
          err instanceof ApiError && err.code === "theme_exists"
            ? "主题名称重复"
            : errorText(err),
      });
    },
  });

  const generateCover = useMutation({
    mutationFn: (job: Job) =>
      api<MediaJob>(`/publish/jobs/${job.id}/cover`, {
        method: "POST",
        body: JSON.stringify({ style: "杂志简约", ratio: "wechat_cover" }),
      }),
    onSuccess: (coverJob, job) => {
      setCoverJobs((prev) => ({ ...prev, [job.id]: coverJob }));
      setFeedback({
        jobId: job.id,
        kind: "ok",
        text: "已提交封面生成任务",
      });
    },
    onError: (err, job) => {
      setFeedback({
        jobId: job.id,
        kind: "error",
        text: errorText(err),
      });
    },
  });

  // 轮询未到终态的封面媒体任务，全部终态后停表。
  const activeCoverJobs = Object.entries(coverJobs).filter(([, mediaJob]) =>
    isMediaJobActive(mediaJob.status),
  );
  const coverPoll = useQuery({
    queryKey: ["cover-jobs", activeCoverJobs.map(([, mediaJob]) => mediaJob.id)],
    queryFn: () =>
      Promise.all(
        activeCoverJobs.map(([, mediaJob]) =>
          api<MediaJob>(
            `/projects/${mediaJob.project_id}/media/jobs/${mediaJob.id}`,
          ),
        ),
      ),
    enabled: activeCoverJobs.length > 0,
    // 查询失败（如内容被删导致 404）时停表，避免每 2 秒无限重试。
    refetchInterval: (query) => (query.state.error ? false : 2000),
  });
  useEffect(() => {
    const updates = coverPoll.data;
    if (!updates) return;
    setCoverJobs((prev) => {
      const next = { ...prev };
      let changed = false;
      for (const publishJobId of Object.keys(next)) {
        const updated = updates.find(
          (item) => item.id === next[publishJobId].id,
        );
        if (updated && updated.status !== next[publishJobId].status) {
          next[publishJobId] = updated;
          changed = true;
        }
      }
      return changed ? next : prev;
    });
  }, [coverPoll.data]);

  const confirmBot = useMutation({
    // 浏览器平台机器人停在 awaiting_confirm 时人工确认发布。
    mutationFn: (job: Job) =>
      api<Job>(`/publish/jobs/${job.id}/confirm`, { method: "POST" }),
    onSuccess: (updated, job) => {
      qc.invalidateQueries({ queryKey: ["jobs"] });
      setFeedback({
        jobId: job.id,
        kind: "ok",
        text: updated.external_url
          ? "已确认发布，链接已回写"
          : "已确认发布",
      });
    },
    onError: (err, job) => {
      setFeedback({
        jobId: job.id,
        kind: "error",
        text: errorText(err),
      });
    },
  });

  async function togglePreview(job: Job) {
    const opening = previewOpen !== job.id;
    setPreviewOpen(opening ? job.id : "");
    if (!opening || !needsBodyFetch(previewBodies[job.id], job.platform)) return;
    await loadPreviewBody(job);
  }

  async function loadPreviewBody(job: Job) {
    setPreviewBodies((prev) => ({
      ...prev,
      [job.id]: { status: "loading", body: "" },
    }));
    try {
      const versions = await api<VersionList>(
        `/contents/${job.content_id}/versions`,
      );
      const latest = [...versions.items].sort((a, b) => b.version - a.version)[0];
      const raw = latest?.body ?? "";
      const body = await resolvePreviewBody(raw, async (refs) => {
        const merged: Record<string, string> = {};
        for (let i = 0; i < refs.length; i += 50) {
          const resp = await api<PreviewUrls>("/assets/preview-urls", {
            method: "POST",
            body: JSON.stringify({ refs: refs.slice(i, i + 50) }),
          });
          Object.assign(merged, resp.urls);
        }
        return merged;
      });
      setPreviewBodies((prev) => ({
        ...prev,
        [job.id]: { status: "ok", body },
      }));
    } catch {
      // 失败不缓存空正文：保留错误态，展开重试时重新拉取。
      setPreviewBodies((prev) => ({
        ...prev,
        [job.id]: { status: "error", body: "" },
      }));
    }
  }

  function toggleSchedule(job: Job) {
    if (scheduleOpen === job.id) {
      setScheduleOpen("");
      return;
    }
    setScheduleOpen(job.id);
    setScheduleDraft(toDatetimeLocal(job.scheduled_at));
    setFeedback(null);
  }

  function saveSchedule(job: Job) {
    const scheduledAt = toScheduledAt(scheduleDraft);
    if (!scheduledAt) {
      setFeedback({
        jobId: job.id,
        kind: "error",
        text: "请选择有效的定时时间",
      });
      return;
    }
    setFeedback(null);
    reschedule.mutate({ job, scheduledAt });
  }

  function submitThemeSave(job: Job) {
    const name = themeSaveName.trim();
    if (name.length < 1 || name.length > 50) {
      setFeedback({
        jobId: job.id,
        kind: "error",
        text: "主题名称需为 1–50 个字符",
      });
      return;
    }
    const key = draftThemes[job.id] ?? "builtin:default";
    const tokens = themeTokens(key);
    if (!tokens) {
      setFeedback({
        jobId: job.id,
        kind: "error",
        text: wechatThemes.isFetching
          ? "主题列表加载中，请稍后再试"
          : "主题不存在，请重新选择主题后再另存",
      });
      return;
    }
    setFeedback(null);
    // Spread into a fresh object so the typed tokens satisfy Record<string, string>
    // (WechatThemeTokens is an interface and carries no index signature).
    saveTheme.mutate({ job, name, tokens: { ...resolveTokens(tokens) } });
  }

  function cancelJob(job: Job) {
    setFeedback(null);
    setCancelingId("");
    act.mutate({ job, action: "cancel" });
  }

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">发布</h1>
          <p className="mt-1 text-sm text-ink-500">
            审阅发布任务：按平台能力自动发布或导出素材包。
          </p>
        </div>
        <div className="flex items-center gap-3 text-xs text-ink-500">
          {canWrite && (
            <Link className="text-brand-700" to="/accounts">
              管理发布账号
            </Link>
          )}
          <span>共 {jobs.data?.total ?? 0} 个任务</span>
        </div>
      </div>

      {jobs.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
      {jobs.isError && (
        <InlineError>{errorText(jobs.error)}</InlineError>
      )}
      {jobs.isSuccess && jobs.data.items.length === 0 && (
        <EmptyState
          title="还没有发布任务"
          hint="在项目详情中创建内容并提交发布，任务会出现在这里。"
          action={
            <Link className="text-brand-700 hover:underline" to="/projects">
              去项目
            </Link>
          }
        />
      )}

      <div className="space-y-3">
        {jobs.data?.items.map((job) => {
          const spec = specFor(job.platform, platformSpecs);
          const capability = spec
            ? capabilityFor(spec, job.content_kind)
            : "pending";
          const action = actionFor(job, platformSpecs);
          const actionNeedsAdmin =
            action?.action === "approve" ||
            action?.action === "execute" ||
            action?.action === "retry" ||
            action?.action === "retry_export";
          const canAct =
            action !== null && (actionNeedsAdmin ? isAdmin : canWrite);
          const pending = act.isPending && act.variables?.job.id === job.id;
          const schedulePending =
            reschedule.isPending && reschedule.variables?.job.id === job.id;
          const note = feedback?.jobId === job.id ? feedback : null;
          const coverJob = coverJobs[job.id] ?? null;
          // 轮询查询失败时该任务的最新状态拿不到，停在错误提示而不是「生成中…」。
          const coverPollFailed =
            coverJob !== null &&
            isMediaJobActive(coverJob.status) &&
            coverPoll.isError;
          const missingAccount =
            capability === "auto_publish" && !job.account_id;
          const accountLabel = job.account_name
            ? job.account_name
            : job.account_id
              ? (accountNames.get(job.account_id) ?? job.account_id)
              : "";
          return (
            <article
              key={job.id}
              className="card p-5"
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <h2 className="font-medium">
                    {platformLabel(job.platform)} ·{" "}
                    {contentKindLabel(job.content_kind)}
                    <span className="ml-2 text-sm font-normal text-ink-500">
                      v{job.content_version}
                    </span>
                  </h2>
                  <p className="mt-1 text-xs text-ink-500">
                    状态：{jobStatusLabel(job.status)} · 创建于{" "}
                    {formatTime(job.created_at)}
                    {job.scheduled_at &&
                      ` · 定时：${formatTime(job.scheduled_at)}`}
                  </p>
                  {capability === "auto_publish" && (
                    <p className="mt-1 text-xs text-ink-500">
                      {job.account_id ? (
                        `发布账号：${accountLabel}`
                      ) : (
                        <>
                          未关联发布账号，
                          <Link className="text-brand-700" to="/accounts">
                            去授权
                          </Link>
                        </>
                      )}
                    </p>
                  )}
                </div>
                <div className="flex flex-wrap items-center justify-end gap-2">
                  {canReject(job) && isAdmin && (
                    <button
                      type="button"
                      className="rounded border border-coral-100 px-4 py-2 text-sm text-honey-600 hover:border-honey-600 disabled:opacity-50"
                      disabled={act.isPending}
                      onClick={() => {
                        setFeedback(null);
                        act.mutate({
                          job,
                          action: "reject",
                          note: notes[job.id] ?? "",
                        });
                      }}
                    >
                      驳回
                    </button>
                  )}
                  {canCancel(job) &&
                    isAdmin &&
                    (cancelingId === job.id ? (
                      <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600">
                        取消后需重新创建任务
                        <button
                          type="button"
                          className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                          disabled={act.isPending}
                          onClick={() => cancelJob(job)}
                        >
                          {act.isPending ? "取消中…" : "确认取消"}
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
                        className="rounded border border-coral-100 px-4 py-2 text-sm text-coral-600 hover:border-coral-100 disabled:opacity-50"
                        disabled={act.isPending}
                        onClick={() => {
                          setFeedback(null);
                          setCancelingId(job.id);
                        }}
                      >
                        取消任务
                      </button>
                    ))}
                  {canReschedule(job) && isAdmin && (
                    <button
                      type="button"
                      className="rounded border border-line px-4 py-2 text-sm text-ink-700 hover:border-ink-300 disabled:opacity-50"
                      disabled={schedulePending}
                      onClick={() => toggleSchedule(job)}
                    >
                      {scheduleOpen === job.id ? "收起定时" : "定时"}
                    </button>
                  )}
                  <button
                    type="button"
                    className="rounded border border-line px-4 py-2 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700"
                    aria-expanded={previewOpen === job.id}
                    onClick={() => void togglePreview(job)}
                  >
                    {previewOpen === job.id ? "收起预览" : "预览"}
                  </button>
                  {job.platform === "wechat" && canWrite && (
                    <span className="flex flex-wrap items-center gap-2">
                      <label className="flex items-center gap-1 text-xs text-ink-500">
                        草稿主题
                        <select
                          className="rounded-lg border border-line bg-white px-2 py-1 text-xs text-ink-700"
                          aria-label="草稿主题"
                          value={draftThemes[job.id] ?? "builtin:default"}
                          onChange={(event) =>
                            setDraftThemes((prev) => ({
                              ...prev,
                              [job.id]: event.target.value,
                            }))
                          }
                        >
                          {BUILTIN_THEMES.map((theme) => (
                            <option
                              key={`builtin:${theme.key}`}
                              value={`builtin:${theme.key}`}
                            >
                              {theme.name}
                            </option>
                          ))}
                          {(wechatThemes.data ?? []).map((theme) => (
                            <option
                              key={`custom:${theme.id}`}
                              value={`custom:${theme.id}`}
                            >
                              {theme.name}
                            </option>
                          ))}
                        </select>
                      </label>
                      {themeSaveJob === job.id ? (
                        <span className="flex flex-wrap items-center gap-2">
                          <input
                            className="input w-44 text-xs text-ink-900"
                            maxLength={50}
                            aria-label="新主题名称"
                            placeholder="新主题名称（1-50 字）"
                            value={themeSaveName}
                            onChange={(event) =>
                              setThemeSaveName(event.target.value)
                            }
                          />
                          <button
                            type="button"
                            className="btn-secondary text-xs"
                            disabled={
                              saveTheme.isPending &&
                              saveTheme.variables?.job.id === job.id
                            }
                            onClick={() => submitThemeSave(job)}
                          >
                            {saveTheme.isPending &&
                            saveTheme.variables?.job.id === job.id
                              ? "保存中…"
                              : "保存为自定义主题"}
                          </button>
                          <button
                            type="button"
                            className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                            onClick={() => {
                              setThemeSaveJob("");
                              setThemeSaveName("");
                            }}
                          >
                            取消
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="rounded border border-line px-4 py-2 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700"
                          onClick={() => {
                            setThemeSaveJob(job.id);
                            setThemeSaveName("");
                            setFeedback(null);
                          }}
                        >
                          另存为主题
                        </button>
                      )}
                      <button
                        type="button"
                        className="rounded border border-line px-4 py-2 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700 disabled:opacity-50"
                        disabled={createDraft.isPending}
                        onClick={() => {
                          setFeedback(null);
                          createDraft.mutate({
                            job,
                            themeId: draftThemeId(
                              draftThemes[job.id] ?? "builtin:default",
                            ),
                          });
                        }}
                      >
                        {createDraft.isPending &&
                        createDraft.variables?.job.id === job.id
                          ? "生成草稿中…"
                          : "生成公众号草稿"}
                      </button>
                      <button
                        type="button"
                        className="rounded border border-line px-4 py-2 text-sm text-ink-700 hover:border-brand-300 hover:text-brand-700 disabled:opacity-50"
                        disabled={coverButtonDisabled(
                          Boolean(imagegen.data?.configured),
                          generateCover.isPending,
                        )}
                        title={
                          imagegen.data && !imagegen.data.configured
                            ? "先在 设置 → 图像模型 配置 DashScope Key"
                            : undefined
                        }
                        onClick={() => {
                          setFeedback(null);
                          generateCover.mutate(job);
                        }}
                      >
                        {generateCover.isPending &&
                        generateCover.variables?.id === job.id
                          ? "生成封面中…"
                          : "生成封面"}
                      </button>
                      {coverJob && (
                        <span className="flex max-w-full flex-col gap-0.5 text-xs">
                          <span
                            className={
                              coverPollFailed || coverJob.status === "failed"
                                ? "text-coral-600"
                                : coverJob.status === "succeeded"
                                  ? "text-brand-600"
                                  : "text-ink-500"
                            }
                          >
                            {coverPollFailed
                              ? "封面生成状态查询失败"
                              : coverJobStatusText(coverJob)}
                          </span>
                          {coverJob.status === "succeeded" && (
                            <span className="text-ink-500">
                              封面已挂到该内容，生成草稿时将自动上传为封面素材
                            </span>
                          )}
                          {coverJob.status === "failed" && (
                            <span className="text-ink-500">
                              可重新点击「生成封面」重试
                            </span>
                          )}
                        </span>
                      )}
                    </span>
                  )}
                  {canWrite &&
                    (confirmDeleteJob === job.id ? (
                      <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-3 py-1.5 text-sm text-coral-600">
                        删除文章「{job.content_title || "未命名"}」会一并删除它的全部发布任务与事件
                        <button
                          type="button"
                          className="rounded bg-coral-600 px-2 py-1 text-xs font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                          disabled={deleteContent.isPending}
                          onClick={() =>
                            deleteContent.mutate({
                              contentId: job.content_id,
                              jobId: job.id,
                            })
                          }
                        >
                          {deleteContent.isPending ? "删除中…" : "确认删除"}
                        </button>
                        <button
                          type="button"
                          className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                          onClick={() => setConfirmDeleteJob("")}
                        >
                          取消
                        </button>
                      </span>
                    ) : (
                      <button
                        type="button"
                        className="rounded border border-coral-100 px-4 py-2 text-sm text-coral-600 hover:border-coral-600"
                        onClick={() => {
                          setFeedback(null);
                          setConfirmDeleteJob(job.id);
                        }}
                      >
                        删除文章
                      </button>
                    ))}
                  {canAct && action ? (
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={
                        act.isPending ||
                        (action.action === "execute" && missingAccount)
                      }
                      title={
                        action.action === "execute" && missingAccount
                          ? `请先为任务关联${spec?.label ?? "平台"}账号`
                          : undefined
                      }
                      onClick={() => {
                        setFeedback(null);
                        act.mutate({
                          job,
                          action: action.action,
                          note: notes[job.id] ?? "",
                        });
                      }}
                    >
                      {pending ? "处理中…" : action.label}
                    </button>
                  ) : job.status === "approved" && action === null ? (
                    capability === "pending" ? (
                      <span className="text-sm text-ink-500">
                        {spec?.note ?? "该平台暂不支持自动发布或导出"}
                      </span>
                    ) : null
                  ) : null}
                </div>
              </div>

              {job.bot_state === "awaiting_confirm" && (
                <div className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded border border-brand-200 bg-brand-50/40 p-3">
                  <div className="min-w-0">
                    <p className="text-sm font-medium text-ink-700">
                      浏览器已生成草稿，等待人工确认发布
                    </p>
                    <p className="mt-1 text-xs text-ink-500">
                      {job.bot_screenshot ? (
                        <>
                          已生成截图：
                          <span className="break-all font-mono">
                            {job.bot_screenshot}
                          </span>
                        </>
                      ) : (
                        "暂无截图"
                      )}
                    </p>
                  </div>
                  {canWrite && (
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={confirmBot.isPending}
                      onClick={() => {
                        setFeedback(null);
                        confirmBot.mutate(job);
                      }}
                    >
                      {confirmBot.isPending &&
                      confirmBot.variables?.id === job.id
                        ? "确认中…"
                        : "确认发布"}
                    </button>
                  )}
                </div>
              )}

              {previewOpen === job.id && (
                <div className="mt-4 max-w-md space-y-2">
                  {previewBodies[job.id]?.status === "loading" && (
                    <p className="text-sm text-ink-500">加载正文…</p>
                  )}
                  {previewBodies[job.id]?.status === "error" && (
                    <div className="space-y-2">
                      <InlineError>正文加载失败，请重试</InlineError>
                      <button
                        type="button"
                        className="btn-secondary text-xs"
                        onClick={() => void loadPreviewBody(job)}
                      >
                        重试
                      </button>
                    </div>
                  )}
                  <PlatformPreview
                    platform={job.platform}
                    contentKind={job.content_kind}
                    title={job.content_title}
                    excerpt={job.content_excerpt}
                    cover={job.content_cover}
                    projectId={job.project_id}
                    accountName={job.account_name}
                    body={previewBodyText(previewBodies[job.id])}
                  />
                </div>
              )}

              {(job.unresolved_comments ?? 0) > 0 && (
                <Link
                  className="mt-3 inline-flex rounded-full bg-honey-100 px-3 py-1 text-xs font-medium text-honey-700 hover:bg-honey-100"
                  to={`/projects/${job.project_id}?review=${job.content_id}`}
                >
                  待处理评论 {job.unresolved_comments} 条
                </Link>
              )}

              {missingAccount && job.status === "approved" && (
                <p className="mt-3 text-sm text-honey-600">
                  该任务创建时未关联账号，请取消后在项目详情重新创建并选择账号。
                </p>
              )}

              {canReject(job) && isAdmin && (
                <input
                  className="mt-3 input text-sm text-ink-900"
                  maxLength={500}
                  value={notes[job.id] ?? ""}
                  onChange={(e) =>
                    setNotes((prev) => ({ ...prev, [job.id]: e.target.value }))
                  }
                  placeholder="驳回原因（可选），会写入发布事件备注"
                />
              )}

              {scheduleOpen === job.id && isAdmin && (
                <div className="mt-3 space-y-2 rounded border border-line bg-white p-3">
                  {quickSlots.length > 0 && (
                    <div className="space-y-1">
                      <span className="text-sm text-ink-500">快捷时段</span>
                      <div className="flex flex-wrap gap-2">
                        {quickSlots.map((slot) => {
                          const value = toDatetimeLocal(slot.scheduledAt);
                          const selected = scheduleDraft === value;
                          return (
                            <button
                              key={slot.scheduledAt}
                              type="button"
                              aria-pressed={selected}
                              className={`rounded-full border px-3 py-1 text-xs transition-colors ${slotChipClass(slot.recommended, selected)}`}
                              onClick={() => setScheduleDraft(value)}
                            >
                              {slot.label}
                              {slot.recommended && (
                                <span className="ml-1 opacity-70">推荐</span>
                              )}
                            </button>
                          );
                        })}
                      </div>
                    </div>
                  )}
                  <div className="flex flex-wrap items-end gap-2">
                    <label className="min-w-56 flex-1 space-y-1 text-sm text-ink-500">
                      <span>定时发布时间</span>
                      <input
                        className="input text-ink-900"
                        type="datetime-local"
                        value={scheduleDraft}
                        onChange={(e) => setScheduleDraft(e.target.value)}
                      />
                    </label>
                    <button
                      type="button"
                      className="btn-primary"
                      disabled={schedulePending || !scheduleDraft}
                      onClick={() => saveSchedule(job)}
                    >
                      {schedulePending ? "保存中…" : "保存"}
                    </button>
                    <button
                      type="button"
                      className="rounded border border-line px-4 py-2 text-sm text-ink-700 disabled:opacity-50"
                      disabled={schedulePending || !job.scheduled_at}
                      onClick={() => {
                        setFeedback(null);
                        reschedule.mutate({ job, scheduledAt: null });
                      }}
                    >
                      清除定时
                    </button>
                  </div>
                  <p className="text-xs text-ink-500">
                    按本机时区解释，提交时转换为 UTC；worker 到期后执行已审核的自动发布任务。
                  </p>
                </div>
              )}

              {job.checks.passed !== undefined && (
                <p
                  className={`mt-3 text-sm ${
                    job.checks.passed ? "text-brand-600" : "text-coral-600"
                  }`}
                >
                  {job.checks.passed ? "发布前检查通过" : "发布前检查未通过"}
                </p>
              )}
              {job.checks.issues && job.checks.issues.length > 0 && (
                <ul className="mt-2 space-y-1">
                  {job.checks.issues.map((issue, index) => (
                    <li
                      key={`${issue.level}-${index}`}
                      className={
                        issue.level === "error"
                          ? "text-sm text-coral-600"
                          : "text-sm text-honey-600"
                      }
                    >
                      [{issueLevelLabel(issue.level)}] {issue.message}
                    </li>
                  ))}
                </ul>
              )}

              {job.error &&
                (job.status === "publish_failed" ||
                  job.status === "export_failed") && (
                  <p className="mt-3 whitespace-pre-wrap text-sm text-coral-600">
                    {job.error}
                  </p>
                )}

              {(job.external_id || job.external_url || job.export_path) && (
                <div className="mt-3 space-y-1 text-xs text-ink-500">
                  {job.external_id && (
                    <p>
                      外部 ID：
                      {job.external_url ? (
                        <a
                          className="text-brand-700"
                          href={job.external_url}
                          target="_blank"
                          rel="noreferrer"
                        >
                          {job.external_id}
                        </a>
                      ) : (
                        <span className="break-all font-mono">
                          {job.external_id}
                        </span>
                      )}
                    </p>
                  )}
                  {job.export_path && (
                    <p>
                      素材包：
                      <span className="break-all font-mono">
                        {job.export_path}
                      </span>
                    </p>
                  )}
                </div>
              )}

              {note && (
                <p
                  className={`mt-3 text-sm ${
                    note.kind === "ok"
                      ? "text-brand-600"
                      : note.kind === "warn"
                        ? "text-honey-600"
                        : "text-coral-600"
                  }`}
                >
                  {note.text}
                </p>
              )}
            </article>
          );
        })}
      </div>
    </div>
  );
}
