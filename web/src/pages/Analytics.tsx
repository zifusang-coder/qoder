import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChangeEvent, useState } from "react";
import { Link } from "react-router-dom";
import {
  engagementPercent,
  rankTimeBuckets,
  sharePercent,
  slotLabel,
  type AnalyticsInsights,
} from "../analytics";
import {
  assignDisabled,
  unmatchedMetricsSummary,
  type UnmatchedMetrics,
} from "../analyticsUnmatched";
import { useAuth } from "../auth-context";
import { api } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import {
  MAPPING_TARGETS,
  mappingIssue,
  mappingTargetLabel,
  parseCsvHeader,
  previewHeadline,
  type ImportPreview,
  type ImportProfile,
} from "../importProfiles";
import {
  errorText,
  platformLabel,
  type Account,
  type AnalyticsOverview,
  type Content,
  type ImportResult,
  type PostmortemResult,
  type ProjectList,
} from "../types";
import { wechatErrorCodeText, wechatErrorText } from "../wechatComments";

const MAX_CSV_BYTES = 5 * 1024 * 1024;

// 与后端 RefreshResult 对齐：批量刷新逐账号返回，失败只带错误码。
interface RefreshResult {
  account_id: string;
  ok: boolean;
  fetched: number;
  matched: number;
  unmatched: number;
  denied: boolean;
  error_code: string | null;
}

type ImportNotice = { kind: "ok" | "warn" | "error"; text: string };
type PostmortemFeedback = {
  contentId: string;
  kind: "ok" | "error";
  text: string;
};
type AssignFeedback = {
  unmatchedId: string;
  kind: "ok" | "error";
  text: string;
};

// 与后端 UnmatchedOut 对齐：metrics.daily 是逐日快照，指派前逐日求和展示。
interface UnmatchedItem {
  id: string;
  platform: string;
  title: string;
  published_at: string;
  metrics: UnmatchedMetrics;
  account_id: string | null;
  resolved_at: string | null;
  resolved_content_id: string | null;
  created_at: string | null;
}

export default function Analytics() {
  const qc = useQueryClient();
  const { canWrite, isAdmin } = useAuth();
  const [projectId, setProjectId] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [refreshResults, setRefreshResults] = useState<
    RefreshResult[] | null
  >(null);
  const [refreshError, setRefreshError] = useState("");
  const [importNotice, setImportNotice] = useState<ImportNotice | null>(null);
  const [postmortemFeedback, setPostmortemFeedback] =
    useState<PostmortemFeedback | null>(null);
  const [deletingId, setDeletingId] = useState("");
  const [profileId, setProfileId] = useState("");
  const [preview, setPreview] = useState<ImportPreview | null>(null);
  const [headers, setHeaders] = useState<string[]>([]);
  const [draftName, setDraftName] = useState("");
  const [draftMappings, setDraftMappings] = useState<Record<string, string>>(
    {},
  );
  const [assignOpen, setAssignOpen] = useState("");
  const [assignProjectId, setAssignProjectId] = useState("");
  const [assignContentId, setAssignContentId] = useState("");
  const [assignFeedback, setAssignFeedback] = useState<AssignFeedback | null>(
    null,
  );

  const projects = useQuery({
    queryKey: ["projects"],
    queryFn: () => api<ProjectList>("/projects"),
  });

  // 刷新结果只带 account_id，管理员额外拉一次账号列表来展示名称。
  const accounts = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api<Account[]>("/accounts"),
    enabled: isAdmin,
  });
  const accountNames = new Map(
    (accounts.data ?? []).map((account) => [account.id, account.name]),
  );

  const refreshMetrics = useMutation({
    mutationFn: () =>
      api<RefreshResult[]>("/analytics/refresh", {
        method: "POST",
        body: JSON.stringify({}),
      }),
    onSuccess: (results) => {
      setRefreshError("");
      setRefreshResults(results);
      // ["analytics"] 前缀同时覆盖 overview、insights 与 unmatched。
      qc.invalidateQueries({ queryKey: ["analytics"] });
    },
    onError: (err) => {
      setRefreshResults(null);
      setRefreshError(wechatErrorText(err));
    },
  });

  const profiles = useQuery({
    queryKey: ["analytics", "import-profiles"],
    queryFn: () => api<ImportProfile[]>("/analytics/import-profiles"),
  });

  const effectiveProjectId = projectId || projects.data?.items[0]?.id || "";

  const overview = useQuery({
    queryKey: ["analytics", "overview", effectiveProjectId],
    queryFn: () =>
      api<AnalyticsOverview>(
        `/analytics/overview?project_id=${encodeURIComponent(effectiveProjectId)}`,
      ),
    enabled: Boolean(effectiveProjectId),
  });

  const insights = useQuery({
    queryKey: ["analytics", "insights", effectiveProjectId],
    queryFn: () =>
      api<AnalyticsInsights>(
        `/analytics/insights?project_id=${encodeURIComponent(effectiveProjectId)}`,
      ),
    enabled: Boolean(effectiveProjectId),
  });

  const unmatched = useQuery({
    queryKey: ["analytics", "unmatched"],
    queryFn: () => api<UnmatchedItem[]>("/analytics/unmatched"),
  });

  // 指派表单：项目选定后加载该项目内容列表，供内容下拉选择。
  const assignContents = useQuery({
    queryKey: ["contents", assignProjectId],
    queryFn: () => api<Content[]>(`/projects/${assignProjectId}/contents`),
    enabled: Boolean(assignOpen) && Boolean(assignProjectId),
  });

  const importCsv = useMutation({
    mutationFn: (selected: File) => {
      const formData = new FormData();
      formData.append("file", selected);
      const query = profileId
        ? `?profile_id=${encodeURIComponent(profileId)}`
        : "";
      return api<ImportResult>(`/analytics/import${query}`, {
        method: "POST",
        body: formData,
      });
    },
    onSuccess: (result) => {
      setPreview(null);
      qc.invalidateQueries({ queryKey: ["analytics"] });
      setImportNotice({
        kind: result.errors.length > 0 ? "warn" : "ok",
        text: `导入成功 ${result.upserted} 行，失败 ${result.errors.length} 行`,
      });
    },
    onError: (err) =>
      setImportNotice({ kind: "error", text: errorText(err) }),
  });

  const previewCsv = useMutation({
    mutationFn: (selected: File) => {
      const formData = new FormData();
      formData.append("file", selected);
      const query = profileId
        ? `?profile_id=${encodeURIComponent(profileId)}`
        : "";
      return api<ImportPreview>(`/analytics/import/preview${query}`, {
        method: "POST",
        body: formData,
      });
    },
    onSuccess: (result) => {
      setImportNotice(null);
      setPreview(result);
    },
    onError: (err) => {
      setPreview(null);
      setImportNotice({ kind: "error", text: errorText(err) });
    },
  });

  const saveProfile = useMutation({
    mutationFn: () =>
      api<ImportProfile>("/analytics/import-profiles", {
        method: "POST",
        body: JSON.stringify({
          name: draftName.trim(),
          platform: "wechat",
          mappings: draftMappings,
        }),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["analytics", "import-profiles"] });
      setDraftName("");
      setImportNotice({ kind: "ok", text: "已保存导入模板" });
    },
    onError: (err) =>
      setImportNotice({ kind: "error", text: errorText(err) }),
  });

  const postmortem = useMutation({
    mutationFn: (contentId: string) =>
      api<PostmortemResult>(`/analytics/contents/${contentId}/postmortem`, {
        method: "POST",
        body: JSON.stringify({}),
      }),
    onSuccess: (result, contentId) => {
      qc.invalidateQueries({ queryKey: ["memories"] });
      setPostmortemFeedback({
        contentId,
        kind: "ok",
        text: `复盘完成，已写入 ${result.memory_ids.length} 条画像记忆`,
      });
    },
    onError: (err, contentId) =>
      setPostmortemFeedback({
        contentId,
        kind: "error",
        text: errorText(err),
      }),
  });

  const remove = useMutation({
    mutationFn: (contentId: string) =>
      api<void>(`/contents/${contentId}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeletingId("");
      setPostmortemFeedback(null);
      qc.invalidateQueries({ queryKey: ["analytics"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
    },
    onError: (err, contentId) =>
      setPostmortemFeedback({
        contentId,
        kind: "error",
        text: errorText(err),
      }),
  });

  const assign = useMutation({
    mutationFn: ({
      item,
      contentId,
    }: {
      item: UnmatchedItem;
      contentId: string;
    }) =>
      api<UnmatchedItem>(`/analytics/unmatched/${item.id}/assign`, {
        method: "POST",
        body: JSON.stringify({ content_id: contentId }),
      }),
    onSuccess: (_result, variables) => {
      // ["analytics"] 前缀同时刷新 unmatched、overview 与 insights。
      qc.invalidateQueries({ queryKey: ["analytics"] });
      setAssignOpen("");
      setAssignContentId("");
      setAssignFeedback({
        unmatchedId: variables.item.id,
        kind: "ok",
        text: "已指派，历史数据已回写到该内容",
      });
    },
    onError: (err, variables) =>
      setAssignFeedback({
        unmatchedId: variables.item.id,
        kind: "error",
        text: errorText(err),
      }),
  });

  async function chooseFile(event: ChangeEvent<HTMLInputElement>) {
    // Capture the selection, then clear the input so picking the same file
    // again (e.g. after a failed import) still fires onChange.
    const selected = event.target.files?.[0] ?? null;
    event.target.value = "";
    importCsv.reset();
    previewCsv.reset();
    setImportNotice(null);
    setPreview(null);
    setFile(selected);
    if (!selected) {
      setHeaders([]);
      return;
    }
    const text = await selected.text();
    const parsed = parseCsvHeader(text);
    setHeaders(parsed);
    const guess: Record<string, string> = {};
    for (const target of MAPPING_TARGETS) {
      if (parsed.includes(target)) guess[target] = target;
    }
    setDraftMappings(guess);
  }

  function submitPreview() {
    if (!file) {
      setImportNotice({ kind: "error", text: "请选择 CSV 文件" });
      return;
    }
    if (file.size > MAX_CSV_BYTES) {
      setImportNotice({ kind: "error", text: "CSV 不能超过 5MB" });
      return;
    }
    previewCsv.mutate(file);
  }

  function submitProfile() {
    if (!draftName.trim()) {
      setImportNotice({ kind: "error", text: "请填写模板名称" });
      return;
    }
    const issue = mappingIssue(draftMappings);
    if (issue) {
      setImportNotice({ kind: "error", text: issue });
      return;
    }
    saveProfile.mutate();
  }

  function submitImport() {
    if (!file) {
      setImportNotice({ kind: "error", text: "请选择 CSV 文件" });
      return;
    }
    if (file.size > MAX_CSV_BYTES) {
      setImportNotice({ kind: "error", text: "CSV 不能超过 5MB" });
      return;
    }
    setImportNotice(null);
    importCsv.mutate(file);
  }

  const totals = overview.data
    ? [
        { label: "阅读", value: overview.data.totals.views },
        { label: "点赞", value: overview.data.totals.likes },
        { label: "评论", value: overview.data.totals.comments },
        { label: "转发", value: overview.data.totals.shares },
        { label: "收藏", value: overview.data.totals.saves },
        { label: "涨粉", value: overview.data.totals.followers_delta },
      ]
    : [];

  const insightData = insights.data;
  const channels = insightData?.channels ?? [];
  const rankedContents = insightData?.contents ?? [];
  const bestSlots = insightData?.best_slots ?? [];
  const timeBuckets = insightData ? rankTimeBuckets(insightData.time_buckets) : [];
  const topChannelViews = channels[0]?.views ?? 0;
  const hasTimeData = insightData?.has_time_data ?? false;
  const publishedContents = insightData?.published_contents ?? 0;

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div>
          <h1 className="text-xl font-semibold">数据</h1>
          <p className="mt-1 text-sm text-ink-500">
            导入发布数据，按渠道、内容和时段查看表现，并生成单篇复盘。
          </p>
        </div>
        {isAdmin && (
          <button
            type="button"
            className="btn-secondary"
            disabled={refreshMetrics.isPending}
            onClick={() => {
              setRefreshError("");
              setRefreshResults(null);
              refreshMetrics.mutate();
            }}
          >
            {refreshMetrics.isPending ? "刷新中…" : "刷新公众号数据"}
          </button>
        )}
      </div>

      {refreshError && <InlineError>{refreshError}</InlineError>}
      {refreshResults && (
        <section className="card card-pad space-y-2">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="text-sm font-semibold">公众号数据刷新结果</h2>
            <span className="text-xs text-ink-500">
              逐账号结果，失败项可稍后重试
            </span>
          </div>
          {refreshResults.length === 0 ? (
            <p className="text-sm text-ink-500">
              没有需要刷新的活跃公众号账号
            </p>
          ) : (
            <ul className="space-y-1 text-sm">
              {refreshResults.map((result) => (
                <li
                  key={result.account_id}
                  className="flex flex-wrap items-baseline gap-2"
                >
                  <span className="font-medium text-ink-900">
                    {accountNames.get(result.account_id) ??
                      `账号 ${result.account_id.slice(0, 8)}`}
                  </span>
                  {result.ok ? (
                    <span className="text-brand-600">
                      {`成功：拉取 ${result.fetched} 篇，匹配 ${result.matched} 篇，未匹配 ${result.unmatched} 篇`}
                      {result.denied ? "（接口权限受限）" : ""}
                    </span>
                  ) : (
                    <span className="text-coral-600">
                      {`失败：${wechatErrorCodeText(result.error_code) || "公众号数据刷新失败，请稍后重试"}`}
                    </span>
                  )}
                </li>
              ))}
            </ul>
          )}
        </section>
      )}

      <div className="grid gap-4 card p-5 md:grid-cols-3">
        <label className="min-w-0 space-y-1 text-sm text-ink-500">
          <span>项目</span>
          <select
            className="input text-ink-900"
            value={effectiveProjectId}
            onChange={(e) => setProjectId(e.target.value)}
            disabled={!projects.data || projects.data.items.length === 0}
          >
            {(projects.data?.items ?? []).map((project) => (
              <option key={project.id} value={project.id}>
                {project.title}
              </option>
            ))}
          </select>
        </label>
        <label className="min-w-0 space-y-1 text-sm text-ink-500">
          <span>导入模板</span>
          <select
            className="input text-ink-900"
            value={profileId}
            onChange={(e) => {
              setProfileId(e.target.value);
              setPreview(null);
            }}
            disabled={!canWrite}
          >
            <option value="">不使用模板（标准表头）</option>
            {(profiles.data ?? []).map((profile) => (
              <option key={profile.id} value={profile.id}>
                {profile.name} · {platformLabel(profile.platform)}
              </option>
            ))}
          </select>
        </label>
        <div className="min-w-0 space-y-1 text-sm text-ink-500">
          <span>导入 CSV</span>
          <div className="flex min-w-0 items-center gap-2">
            <input
              className="min-w-0 flex-1 text-sm text-ink-700 file:mr-3 file:rounded file:border-0 file:bg-brand-50 file:px-3 file:py-1.5 file:text-ink-700"
              type="file"
              accept=".csv"
              aria-label="导入 CSV 文件"
              disabled={!canWrite}
              onChange={chooseFile}
            />
            <button
              type="button"
              className="btn-secondary"
              disabled={!canWrite || !file || previewCsv.isPending}
              onClick={submitPreview}
            >
              {previewCsv.isPending ? "校验中…" : "预览校验"}
            </button>
            <button
              type="button"
              className="btn-primary"
              disabled={!canWrite || !file || importCsv.isPending}
              onClick={submitImport}
            >
              {importCsv.isPending ? "导入中…" : "确认导入"}
            </button>
          </div>
          {file && (
            <p className="truncate text-xs text-ink-500">已选择：{file.name}</p>
          )}
        </div>
      </div>

      {projects.isError && (
        <InlineError>{errorText(projects.error)}</InlineError>
      )}
      {projects.isSuccess && projects.data.items.length === 0 && (
        <EmptyState
          title="还没有项目"
          hint="先创建项目并导入发布数据，分析页才会有内容。"
          action={
            <Link className="text-brand-700 hover:underline" to="/projects">
              创建项目
            </Link>
          }
        />
      )}

      {importNotice && (
        <p
          className={`text-sm ${
            importNotice.kind === "ok"
              ? "text-brand-600"
              : importNotice.kind === "warn"
                ? "text-honey-600"
                : "text-coral-600"
          }`}
        >
          {importNotice.text}
        </p>
      )}
      {importCsv.data && importCsv.data.errors.length > 0 && (
        <ul className="space-y-1 text-xs text-coral-600">
          {importCsv.data.errors.slice(0, 10).map((error, index) => (
            <li key={index}>{error}</li>
          ))}
        </ul>
      )}

      {preview && (
        <section className="card card-pad space-y-2">
          <h2 className="text-sm font-semibold">预览校验</h2>
          <p className="text-sm text-ink-700">{previewHeadline(preview)}</p>
          {preview.errors.length > 0 && (
            <ul className="space-y-1 text-xs text-coral-600">
              {preview.errors.slice(0, 10).map((message) => (
                <li key={message}>{message}</li>
              ))}
            </ul>
          )}
          {preview.sample.length > 0 && (
            <div className="overflow-x-auto">
              <table className="min-w-full text-xs">
                <thead>
                  <tr className="text-left text-ink-500">
                    <th className="py-1 pr-3">内容</th>
                    <th className="py-1 pr-3">平台</th>
                    <th className="py-1 pr-3">日期</th>
                    <th className="py-1 pr-3">阅读</th>
                    <th className="py-1">点赞</th>
                  </tr>
                </thead>
                <tbody>
                  {preview.sample.map((row) => (
                    <tr
                      key={`${row.content_id}-${row.captured_at}`}
                      className="border-t border-line"
                    >
                      <td className="py-1 pr-3">{row.content_id.slice(0, 8)}</td>
                      <td className="py-1 pr-3">{platformLabel(row.platform)}</td>
                      <td className="py-1 pr-3">{row.captured_at}</td>
                      <td className="py-1 pr-3">{row.views}</td>
                      <td className="py-1">{row.likes}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {canWrite && headers.length > 0 && (
        <section className="card card-pad space-y-3">
          <h2 className="text-sm font-semibold">存为导入模板</h2>
          <p className="text-xs text-ink-500">
            CSV 表头：{headers.join("、")}
          </p>
          <label className="block space-y-1 text-sm text-ink-500">
            <span>模板名称</span>
            <input
              className="input text-ink-900"
              maxLength={50}
              value={draftName}
              onChange={(e) => setDraftName(e.target.value)}
            />
          </label>
          <div className="grid gap-2 md:grid-cols-2">
            {MAPPING_TARGETS.map((target) => (
              <label key={target} className="space-y-1 text-sm text-ink-500">
                <span>{mappingTargetLabel(target)}</span>
                <select
                  className="input text-ink-900"
                  value={draftMappings[target] ?? ""}
                  onChange={(e) =>
                    setDraftMappings((prev) => {
                      const next = { ...prev };
                      if (e.target.value) next[target] = e.target.value;
                      else delete next[target];
                      return next;
                    })
                  }
                >
                  <option value="">不映射</option>
                  {headers.map((header) => (
                    <option key={header} value={header}>
                      {header}
                    </option>
                  ))}
                </select>
              </label>
            ))}
          </div>
          <button
            type="button"
            className="btn-secondary"
            disabled={saveProfile.isPending}
            onClick={submitProfile}
          >
            {saveProfile.isPending ? "保存中…" : "保存模板"}
          </button>
        </section>
      )}

      {overview.isLoading && (
        <p className="text-sm text-ink-500">加载中…</p>
      )}
      {overview.isError && (
        <InlineError>{errorText(overview.error)}</InlineError>
      )}

      {overview.data && (
        <>
          <section className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
            {totals.map((item) => (
              <div
                key={item.label}
                className="card p-4"
              >
                <p className="text-xs text-ink-500">{item.label}</p>
                <p className="mt-1 text-lg font-semibold">
                  {item.value.toLocaleString("zh-CN")}
                </p>
              </div>
            ))}
            <div className="col-span-2 rounded-xl border border-brand-100 bg-surface p-4 sm:col-span-3 lg:col-span-6">
              <p className="text-xs text-ink-500">互动率</p>
              <p className="mt-1 text-lg font-semibold text-brand-700">
                {(overview.data.engagement_rate * 100).toFixed(2)}%
              </p>
            </div>
          </section>

          {insights.isError && (
            <InlineError>{errorText(insights.error)}</InlineError>
          )}

          {channels.length > 0 && (
            <section className="grid gap-4 lg:grid-cols-3">
              <div className="card p-5 lg:col-span-2">
                <div className="flex items-baseline justify-between">
                  <h2 className="font-semibold">渠道表现</h2>
                  <span className="text-xs text-ink-500">按阅读量排序</span>
                </div>
                <ul className="mt-4 space-y-4">
                  {channels.map((channel) => (
                    <li key={channel.platform}>
                      <div className="flex flex-wrap items-baseline justify-between gap-1 text-sm">
                        <span className="font-medium text-ink-900">
                          {platformLabel(channel.platform)}
                        </span>
                        <span className="text-xs text-ink-500">
                          {channel.contents} 篇 · 互动率{" "}
                          {engagementPercent(channel.engagement_rate)}
                        </span>
                      </div>
                      <div className="mt-1.5 h-2 overflow-hidden rounded-full bg-brand-50">
                        <div
                          aria-hidden="true"
                          className="h-full rounded-full bg-brand-500"
                          style={{
                            width: `${sharePercent(channel.views, topChannelViews)}%`,
                          }}
                        />
                      </div>
                      <p className="mt-1 text-xs text-ink-500">
                        {channel.views.toLocaleString("zh-CN")} 阅读 ·{" "}
                        {channel.interactions.toLocaleString("zh-CN")} 次互动
                      </p>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="card flex flex-col p-5">
                <div className="flex items-baseline justify-between">
                  <h2 className="font-semibold">最佳发布时间</h2>
                  <span
                    className={
                      hasTimeData
                        ? "badge bg-mint-50 text-mint-700"
                        : "badge bg-honey-50 text-honey-700"
                    }
                  >
                    {hasTimeData ? "基于历史" : "通用建议"}
                  </span>
                </div>
                <div className="mt-3 flex flex-wrap gap-2">
                  {bestSlots.map((slot) => (
                    <span
                      key={`${slot.weekday ?? "any"}-${slot.hour}`}
                      className="rounded-full border border-brand-200 bg-brand-50 px-3 py-1 text-xs font-medium text-brand-700"
                    >
                      {slotLabel(slot.weekday, slot.hour)}
                    </span>
                  ))}
                </div>
                <p className="mt-auto pt-3 text-xs leading-relaxed text-ink-500">
                  {hasTimeData
                    ? `根据 ${publishedContents} 篇按时段发布的内容表现排序，样本越多越准。`
                    : "还没有可参考的发布历史，先给出通用建议时段；导入数据并完成发布后会自动按实际表现推荐。"}
                </p>
              </div>
            </section>
          )}

          {rankedContents.length > 0 && (
            <section className="overflow-x-auto card">
              <div className="flex items-baseline justify-between px-4 pt-4">
                <h2 className="font-semibold">内容排行</h2>
                <span className="text-xs text-ink-500">按互动量排序</span>
              </div>
              <table className="table1 w-full min-w-[560px] text-left">
                <thead className="border-b border-line-strong">
                  <tr>
                    <th className="px-4 py-3 font-medium">#</th>
                    <th className="px-4 py-3 font-medium">内容</th>
                    <th className="px-4 py-3 font-medium">平台</th>
                    <th className="px-4 py-3 font-medium">阅读</th>
                    <th className="px-4 py-3 font-medium">互动</th>
                    <th className="px-4 py-3 font-medium">互动率</th>
                  </tr>
                </thead>
                <tbody>
                  {rankedContents.map((item, index) => (
                    <tr
                      key={item.content_id}
                      className="border-b border-line last:border-0"
                    >
                      <td className="px-4 py-3 text-ink-500">{index + 1}</td>
                      <td className="px-4 py-3 font-medium">
                        {item.title || "未命名内容"}
                      </td>
                      <td className="px-4 py-3 text-ink-700">
                        {platformLabel(item.platform)}
                      </td>
                      <td className="px-4 py-3">
                        {item.views.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3">
                        {item.interactions.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3 text-ink-700">
                        {engagementPercent(item.engagement_rate)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          {hasTimeData && (
            <section className="overflow-x-auto card">
              <div className="flex items-baseline justify-between px-4 pt-4">
                <h2 className="font-semibold">时段表现</h2>
                <span className="text-xs text-ink-500">
                  按平均互动排序，最多展示 8 个时段
                </span>
              </div>
              <table className="table1 w-full min-w-[520px] text-left">
                <thead className="border-b border-line-strong">
                  <tr>
                    <th className="px-4 py-3 font-medium">时段</th>
                    <th className="px-4 py-3 font-medium">样本</th>
                    <th className="px-4 py-3 font-medium">平均阅读</th>
                    <th className="px-4 py-3 font-medium">平均互动</th>
                    <th className="px-4 py-3 font-medium">互动率</th>
                  </tr>
                </thead>
                <tbody>
                  {timeBuckets.map((bucket) => (
                    <tr
                      key={`${bucket.weekday}-${bucket.hour}`}
                      className="border-b border-line last:border-0"
                    >
                      <td className="px-4 py-3 font-medium">
                        {slotLabel(bucket.weekday, bucket.hour)}
                      </td>
                      <td className="px-4 py-3 text-ink-500">
                        {bucket.samples}
                      </td>
                      <td className="px-4 py-3">
                        {bucket.avg_views.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3">
                        {bucket.avg_interactions.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3 text-ink-700">
                        {engagementPercent(bucket.engagement_rate)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </section>
          )}

          <section className="overflow-x-auto card">
            <div className="flex items-baseline justify-between px-4 pt-4">
              <h2 className="font-semibold">全部内容</h2>
              <span className="text-xs text-ink-500">查看采集时间并生成复盘</span>
            </div>
            <table className="table1 w-full min-w-[560px] text-left">
              <thead className="border-b border-line-strong">
                <tr>
                  <th className="px-4 py-3 font-medium">内容</th>
                  <th className="px-4 py-3 font-medium">平台</th>
                  <th className="px-4 py-3 font-medium">阅读</th>
                  <th className="px-4 py-3 font-medium">点赞</th>
                  <th className="px-4 py-3 font-medium">操作</th>
                </tr>
              </thead>
              <tbody>
                {overview.data.items.length === 0 && (
                  <tr>
                    <td
                      className="px-4 py-4 text-ink-500"
                      colSpan={5}
                    >
                      暂无内容。
                    </td>
                  </tr>
                )}
                {overview.data.items.map((item) => {
                  const feedback =
                    postmortemFeedback?.contentId === item.content_id
                      ? postmortemFeedback
                      : null;
                  const pending =
                    (postmortem.isPending &&
                      postmortem.variables === item.content_id) ||
                    (remove.isPending && remove.variables === item.content_id);
                  return (
                    <tr
                      key={item.content_id}
                      className="border-b border-line last:border-0"
                    >
                      <td className="px-4 py-3">
                        <span className="font-medium">
                          {item.title || "未命名内容"}
                        </span>
                        <span className="mt-1 block text-xs text-ink-500">
                          {item.has_data && item.captured_at
                            ? `采集于 ${item.captured_at}`
                            : "暂无数据"}
                        </span>
                      </td>
                      <td className="px-4 py-3 text-ink-700">
                        {platformLabel(item.platform)}
                      </td>
                      <td className="px-4 py-3">
                        {item.has_data
                          ? item.views.toLocaleString("zh-CN")
                          : "—"}
                      </td>
                      <td className="px-4 py-3">
                        {item.has_data
                          ? item.likes.toLocaleString("zh-CN")
                          : "—"}
                      </td>
                      <td className="px-4 py-3">
                        <button
                          type="button"
                          className="rounded border border-line px-3 py-1.5 text-xs text-ink-700 hover:border-ink-300 disabled:opacity-50"
                          disabled={
                            !canWrite || !item.has_data || postmortem.isPending
                          }
                          title={
                            !canWrite
                              ? "只读成员不能生成复盘"
                              : item.has_data
                                ? undefined
                                : "请先导入该内容的发布数据"
                          }
                          onClick={() => {
                            setPostmortemFeedback(null);
                            postmortem.mutate(item.content_id);
                          }}
                        >
                          {pending ? "复盘中…" : "复盘"}
                        </button>
                        {canWrite &&
                          (deletingId === item.content_id ? (
                            <span className="mt-1 flex flex-wrap items-center gap-1 text-xs text-coral-600">
                              删除后无法恢复
                              <button
                                type="button"
                                className="rounded bg-coral-600 px-2 py-1 font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                                disabled={remove.isPending}
                                onClick={() => remove.mutate(item.content_id)}
                              >
                                {remove.isPending ? "删除中…" : "确认"}
                              </button>
                              <button
                                type="button"
                                className="rounded px-1 py-1 text-ink-500 hover:text-ink-900"
                                onClick={() => setDeletingId("")}
                              >
                                取消
                              </button>
                            </span>
                          ) : (
                            <button
                              type="button"
                              className="mt-1 rounded border border-coral-100 px-3 py-1.5 text-xs text-coral-600 hover:border-coral-600 disabled:opacity-50"
                              disabled={pending}
                              onClick={() => {
                                setDeletingId(item.content_id);
                                setPostmortemFeedback(null);
                              }}
                            >
                              删除
                            </button>
                          ))}
                        {feedback && (
                          <p
                            className={`mt-1 text-xs ${
                              feedback.kind === "ok"
                                ? "text-brand-600"
                                : "text-coral-600"
                            }`}
                          >
                            {feedback.text}
                          </p>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </section>
        </>
      )}

      <section className="card card-pad space-y-3">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-semibold">公众号数据未匹配</h2>
          <span className="text-xs text-ink-500">
            指派后历史数据会回写到对应内容
          </span>
        </div>
        {unmatched.isLoading && (
          <p className="text-sm text-ink-500">加载中…</p>
        )}
        {unmatched.isError && (
          <InlineError>{errorText(unmatched.error)}</InlineError>
        )}
        {unmatched.isSuccess && unmatched.data.length === 0 && (
          <p className="text-sm text-ink-500">没有未匹配的公众号文章</p>
        )}
        {unmatched.data && unmatched.data.length > 0 && (
          <div className="overflow-x-auto">
            <table className="table1 w-full min-w-[760px] text-left">
              <thead className="border-b border-line-strong">
                <tr>
                  <th className="px-4 py-3 font-medium">标题</th>
                  <th className="px-4 py-3 font-medium">发布日期</th>
                  <th className="px-4 py-3 font-medium">阅读</th>
                  <th className="px-4 py-3 font-medium">点赞</th>
                  <th className="px-4 py-3 font-medium">分享</th>
                  <th className="px-4 py-3 font-medium">收藏</th>
                  <th className="px-4 py-3 font-medium">指派</th>
                </tr>
              </thead>
              <tbody>
                {unmatched.data.map((item) => {
                  const summary = unmatchedMetricsSummary(item.metrics);
                  const pending =
                    assign.isPending && assign.variables?.item.id === item.id;
                  const feedback =
                    assignFeedback?.unmatchedId === item.id
                      ? assignFeedback
                      : null;
                  return (
                    <tr
                      key={item.id}
                      className="border-b border-line last:border-0"
                    >
                      <td className="px-4 py-3 font-medium">
                        {item.title || "未命名文章"}
                      </td>
                      <td className="px-4 py-3 text-ink-700">
                        {item.published_at}
                      </td>
                      <td className="px-4 py-3">
                        {summary.views.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3">
                        {summary.likes.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3">
                        {summary.shares.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3">
                        {summary.saves.toLocaleString("zh-CN")}
                      </td>
                      <td className="px-4 py-3">
                        {!canWrite ? (
                          <span className="text-xs text-ink-500">
                            只读成员不能指派
                          </span>
                        ) : assignOpen === item.id ? (
                          <span className="flex flex-wrap items-center gap-2 text-xs">
                            <select
                              className="input max-w-44 text-xs text-ink-900"
                              aria-label="选择项目"
                              value={assignProjectId}
                              onChange={(event) => {
                                setAssignProjectId(event.target.value);
                                setAssignContentId("");
                              }}
                            >
                              <option value="">选择项目</option>
                              {(projects.data?.items ?? []).map((project) => (
                                <option key={project.id} value={project.id}>
                                  {project.title}
                                </option>
                              ))}
                            </select>
                            <select
                              className="input max-w-44 text-xs text-ink-900"
                              aria-label="选择内容"
                              value={assignContentId}
                              disabled={
                                !assignProjectId || assignContents.isLoading
                              }
                              onChange={(event) =>
                                setAssignContentId(event.target.value)
                              }
                            >
                              <option value="">选择内容</option>
                              {(assignContents.data ?? []).map((content) => (
                                <option key={content.id} value={content.id}>
                                  {content.title || "未命名内容"}
                                </option>
                              ))}
                            </select>
                            <button
                              type="button"
                              className="btn-primary text-xs"
                              disabled={
                                assignDisabled(assignContentId) ||
                                assign.isPending
                              }
                              onClick={() =>
                                assign.mutate({
                                  item,
                                  contentId: assignContentId,
                                })
                              }
                            >
                              {pending ? "指派中…" : "指派"}
                            </button>
                            <button
                              type="button"
                              className="rounded px-2 py-1 text-xs text-ink-500 hover:text-ink-900"
                              onClick={() => {
                                setAssignOpen("");
                                setAssignFeedback(null);
                              }}
                            >
                              返回
                            </button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="rounded border border-line px-3 py-1.5 text-xs text-ink-700 hover:border-brand-300 disabled:opacity-50"
                            onClick={() => {
                              setAssignOpen(item.id);
                              setAssignProjectId(effectiveProjectId);
                              setAssignContentId("");
                              setAssignFeedback(null);
                            }}
                          >
                            指派
                          </button>
                        )}
                        {assignOpen === item.id && assignContents.isError && (
                          <p className="mt-1 text-xs text-coral-600">
                            内容列表加载失败，请重选项目重试
                          </p>
                        )}
                        {feedback && (
                          <p
                            className={`mt-1 text-xs ${
                              feedback.kind === "ok"
                                ? "text-brand-600"
                                : "text-coral-600"
                            }`}
                          >
                            {feedback.text}
                          </p>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
