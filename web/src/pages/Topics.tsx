import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useAuth } from "../auth-context";
import { api } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import {
  matchesWatch,
  topicStatusLabel,
  trendPlatformLabel,
  type TopicIdea,
  type TopicList,
  type TrendList,
  type TrendWatch,
  type WatchList,
} from "../topics";
import {
  relativeTime,
  sourceBadge,
  trendSourcePlatformLabel,
  type TrendSourceList,
} from "../trendSources";
import { errorText } from "../types";

const WATCH_PLATFORM_OPTIONS = ["", "weibo", "zhihu", "toutiao"] as const;
const TOPIC_STATUS_OPTIONS = ["suggested", "selected", "archived"] as const;

interface TopicDraft {
  id: string;
  title: string;
  angle: string;
  status: string;
}

function formatHeat(heat: number): string {
  return Math.round(heat).toLocaleString("zh-CN");
}

function formatTime(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function topicStatusClass(status: string): string {
  if (status === "selected") return "bg-mint-100 text-mint-700";
  if (status === "archived") return "bg-brand-50 text-ink-500";
  return "bg-honey-100 text-honey-700";
}

export default function Topics() {
  const qc = useQueryClient();
  const navigate = useNavigate();
  const { canWrite } = useAuth();
  const [keyword, setKeyword] = useState("");
  const [platform, setPlatform] = useState("");
  const [watchMessage, setWatchMessage] = useState("");
  const [topicMessage, setTopicMessage] = useState("");
  const [deletingId, setDeletingId] = useState("");
  const [editing, setEditing] = useState<TopicDraft | null>(null);
  const [confirmTopicDeleteId, setConfirmTopicDeleteId] = useState("");

  const trends = useQuery({
    queryKey: ["trends"],
    queryFn: () => api<TrendList>("/trends?hours=48"),
  });
  const watches = useQuery({
    queryKey: ["trend-watches"],
    queryFn: () => api<WatchList>("/trends/watches"),
  });
  const topics = useQuery({
    queryKey: ["topics"],
    queryFn: () => api<TopicList>("/topics"),
  });
  // 来源健康度仅作展示：请求失败时静默不渲染该行，不影响页面其余部分。
  const sources = useQuery({
    queryKey: ["trend-sources"],
    queryFn: () => api<TrendSourceList>("/trends/sources"),
    retry: false,
  });

  const addWatch = useMutation({
    mutationFn: (payload: {
      keyword: string;
      platform: string;
      min_heat: number;
    }) =>
      api<TrendWatch>("/trends/watches", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: (_watch, payload) => {
      qc.invalidateQueries({ queryKey: ["trend-watches"] });
      qc.invalidateQueries({ queryKey: ["trends"] });
      setKeyword((prev) => (prev.trim() === payload.keyword ? "" : prev));
      setWatchMessage("");
    },
    onError: (err) => setWatchMessage(errorText(err)),
  });

  const removeWatch = useMutation({
    mutationFn: (id: string) =>
      api<void>(`/trends/watches/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setDeletingId("");
      setWatchMessage("");
      qc.invalidateQueries({ queryKey: ["trend-watches"] });
      qc.invalidateQueries({ queryKey: ["trends"] });
    },
    onError: (err) => setWatchMessage(errorText(err)),
  });

  const promote = useMutation({
    mutationFn: (id: string) =>
      api<{ topic_id: string; project_id: string }>(`/topics/${id}/promote`, {
        method: "POST",
      }),
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ["topics"] });
      qc.invalidateQueries({ queryKey: ["projects"] });
      navigate(`/projects/${result.project_id}`);
    },
    onError: (err) => setTopicMessage(errorText(err)),
  });

  const updateTopic = useMutation({
    mutationFn: (draft: TopicDraft) =>
      api<TopicIdea>(`/topics/${draft.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: draft.title,
          angle: draft.angle,
          status: draft.status,
        }),
      }),
    onSuccess: () => {
      setEditing(null);
      setTopicMessage("");
      qc.invalidateQueries({ queryKey: ["topics"] });
    },
    onError: (err) => setTopicMessage(errorText(err)),
  });

  const deleteTopic = useMutation({
    mutationFn: (id: string) => api<void>(`/topics/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      setConfirmTopicDeleteId("");
      setTopicMessage("");
      qc.invalidateQueries({ queryKey: ["topics"] });
    },
    onError: (err) => setTopicMessage(errorText(err)),
  });

  const trendItems = trends.data?.items ?? [];
  const watchItems = watches.data?.items ?? [];
  const topicItems = topics.data?.items ?? [];
  const sourceItems =
    sources.isSuccess && sources.data ? sources.data.items : [];

  function submitWatch(event: FormEvent) {
    event.preventDefault();
    setWatchMessage("");
    const trimmed = keyword.trim();
    if (!trimmed) {
      setWatchMessage("请填写关键词");
      return;
    }
    addWatch.mutate({ keyword: trimmed, platform, min_heat: 0 });
  }

  function submitTopicEdit(event: FormEvent) {
    event.preventDefault();
    if (!editing) return;
    const title = editing.title.trim();
    if (!title) {
      setTopicMessage("请填写标题");
      return;
    }
    setTopicMessage("");
    updateTopic.mutate({ ...editing, title });
  }

  return (
    <div className="space-y-6">
      <div>
        <h1 className="text-xl font-semibold">选题</h1>
        <p className="mt-1 text-sm text-ink-500">
          从热榜捕捉信号，用关键词规则筛选线索，再把选题一键沉淀为项目。
        </p>
        {!canWrite && (
          <p className="mt-1 text-xs text-ink-500">
            只读角色可以浏览热榜与选题，添加关键词和生成项目需要编辑权限。
          </p>
        )}
      </div>

      {sourceItems.length > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          {sourceItems.map((source) => {
            const badge = sourceBadge(source.status);
            return (
              <span
                key={source.platform}
                className="inline-flex items-center gap-2 rounded-full border border-line bg-white/80 px-3 py-1 text-xs text-ink-500"
              >
                <span className="font-medium text-ink-700">
                  {trendSourcePlatformLabel(source.platform)}
                </span>
                <span className={badge.cls}>{badge.label}</span>
                <span>最近成功 {relativeTime(source.last_success_at)}</span>
              </span>
            );
          })}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[1fr_360px]">
        <section className="space-y-3 card p-6">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <h2 className="font-medium">热榜</h2>
            <span className="text-xs text-ink-500">最近 48 小时</span>
          </div>
          {trends.isLoading && (
            <p className="text-sm text-ink-500">加载中…</p>
          )}
          {trends.isError && (
            <InlineError>{errorText(trends.error)}</InlineError>
          )}
          {trends.isSuccess && trendItems.length === 0 && (
            <EmptyState
              title="还没有热榜数据"
              hint="抓取任务每 20 分钟运行一次，稍后回来看看。"
            />
          )}
          <ul className="space-y-2">
            {trendItems.map((trend) => (
              <li
                key={trend.id}
                className="rounded border border-line bg-white p-3 text-sm"
              >
                <div className="flex flex-wrap items-start gap-2">
                  <span className="badge bg-brand-50 text-ink-700">
                    {trendPlatformLabel(trend.platform)}
                  </span>
                  {trend.url ? (
                    <a
                      className="min-w-0 flex-1 text-ink-900 hover:text-brand-700"
                      href={trend.url}
                      target="_blank"
                      rel="noreferrer"
                    >
                      {trend.title}
                    </a>
                  ) : (
                    <span className="min-w-0 flex-1">{trend.title}</span>
                  )}
                  {trend.matched && (
                    <span className="badge bg-mint-100 text-mint-700">
                      命中关键词
                    </span>
                  )}
                </div>
                <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-500">
                  {trend.rank !== null && <span>排名 {trend.rank}</span>}
                  {trend.heat !== null && (
                    <span>热度 {formatHeat(trend.heat)}</span>
                  )}
                  <span>{formatTime(trend.fetched_at)}</span>
                </p>
              </li>
            ))}
          </ul>
        </section>

        <section className="space-y-3 card p-6">
          <h2 className="font-medium">关键词规则</h2>
          {canWrite && (
            <form className="space-y-2" onSubmit={submitWatch}>
              <label className="block space-y-1 text-sm text-ink-500">
                <span>关键词</span>
                <input
                  className="input text-ink-900"
                  maxLength={64}
                  value={keyword}
                  onChange={(e) => setKeyword(e.target.value)}
                  placeholder="例如：AI 写作"
                />
              </label>
              <label className="block space-y-1 text-sm text-ink-500">
                <span>平台</span>
                <select
                  className="input text-ink-900"
                  value={platform}
                  onChange={(e) => setPlatform(e.target.value)}
                >
                  {WATCH_PLATFORM_OPTIONS.map((value) => (
                    <option key={value || "all"} value={value}>
                      {value ? trendPlatformLabel(value) : "不限平台"}
                    </option>
                  ))}
                </select>
              </label>
              <button
                className="btn-primary w-full"
                disabled={addWatch.isPending}
              >
                {addWatch.isPending ? "添加中…" : "添加关键词"}
              </button>
            </form>
          )}
          {watchMessage && (
            <p className="text-sm text-coral-600">{watchMessage}</p>
          )}
          {watches.isLoading && (
            <p className="text-sm text-ink-500">加载中…</p>
          )}
          {watches.isError && (
            <InlineError>{errorText(watches.error)}</InlineError>
          )}
          {watches.isSuccess && watchItems.length === 0 && (
            <EmptyState
              title="还没有关键词规则"
              hint="添加关键词后，命中的热榜条目会被标记，并定期生成选题。"
            />
          )}
          <ul className="space-y-2">
            {watchItems.map((watch) => {
              const hitCount = trendItems.filter((trend) =>
                matchesWatch(trend.title, watch, trend.platform),
              ).length;
              return (
                <li
                  key={watch.id}
                  className="rounded border border-line bg-white p-3 text-sm"
                >
                  <div className="flex flex-wrap items-start justify-between gap-2">
                    <div className="min-w-0">
                      <p className="font-medium">{watch.keyword}</p>
                      <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-500">
                        <span>
                          {watch.platform
                            ? trendPlatformLabel(watch.platform)
                            : "不限平台"}
                        </span>
                        <span>热度门槛 {formatHeat(watch.min_heat)}</span>
                        {!watch.enabled && <span>已停用</span>}
                        <span>
                          {hitCount > 0
                            ? `当前命中 ${hitCount} 条`
                            : "暂无命中"}
                        </span>
                      </p>
                    </div>
                    {canWrite &&
                      (deletingId === watch.id ? (
                        <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-2 py-1 text-xs text-coral-600">
                          删除规则后不再提醒
                          <button
                            type="button"
                            className="rounded bg-coral-600 px-2 py-1 font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                            disabled={removeWatch.isPending}
                            onClick={() => removeWatch.mutate(watch.id)}
                          >
                            {removeWatch.isPending ? "删除中…" : "确认删除"}
                          </button>
                          <button
                            type="button"
                            className="rounded px-2 py-1 text-ink-500 hover:text-ink-900"
                            onClick={() => setDeletingId("")}
                          >
                            取消
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="rounded border border-coral-100 px-2 py-1 text-xs text-coral-600 hover:border-coral-600"
                          onClick={() => {
                            setDeletingId(watch.id);
                            setWatchMessage("");
                          }}
                        >
                          删除
                        </button>
                      ))}
                  </div>
                </li>
              );
            })}
          </ul>
        </section>
      </div>

      <section className="space-y-3 card p-6">
        <h2 className="font-medium">选题池</h2>
        {topicMessage && (
          <p className="text-sm text-coral-600">{topicMessage}</p>
        )}
        {topics.isLoading && (
          <p className="text-sm text-ink-500">加载中…</p>
        )}
        {topics.isError && (
          <InlineError>{errorText(topics.error)}</InlineError>
        )}
        {topics.isSuccess && topicItems.length === 0 && (
          <EmptyState
            title="还没有选题"
            hint="启用关键词规则后系统会定期生成选题；也可以在 AI 助理里直接让助理给出选题。"
          />
        )}
        <ul className="space-y-2">
          {topicItems.map((topic) => {
            const draft = editing?.id === topic.id ? editing : null;
            return (
              <li
                key={topic.id}
                className="rounded border border-line bg-white p-3 text-sm"
              >
                {draft ? (
                  <form className="space-y-2" onSubmit={submitTopicEdit}>
                    <label className="block space-y-1 text-xs text-ink-500">
                      <span>标题</span>
                      <input
                        className="input text-ink-900"
                        maxLength={300}
                        value={draft.title}
                        onChange={(event) =>
                          setEditing({ ...draft, title: event.target.value })
                        }
                      />
                    </label>
                    <label className="block space-y-1 text-xs text-ink-500">
                      <span>角度</span>
                      <textarea
                        className="input min-h-16 text-ink-900"
                        value={draft.angle}
                        onChange={(event) =>
                          setEditing({ ...draft, angle: event.target.value })
                        }
                      />
                    </label>
                    <label className="block space-y-1 text-xs text-ink-500">
                      <span>状态</span>
                      <select
                        className="input text-ink-900"
                        value={draft.status}
                        onChange={(event) =>
                          setEditing({ ...draft, status: event.target.value })
                        }
                      >
                        {TOPIC_STATUS_OPTIONS.map((status) => (
                          <option key={status} value={status}>
                            {topicStatusLabel(status)}
                          </option>
                        ))}
                      </select>
                    </label>
                    <div className="flex flex-wrap items-center gap-2">
                      <button
                        className="btn-primary"
                        disabled={updateTopic.isPending}
                      >
                        {updateTopic.isPending ? "保存中…" : "保存"}
                      </button>
                      <button
                        type="button"
                        className="btn-secondary"
                        onClick={() => {
                          setEditing(null);
                          setTopicMessage("");
                        }}
                      >
                        取消
                      </button>
                    </div>
                  </form>
                ) : (
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-medium">{topic.title}</span>
                        <span
                          className={`badge ${topicStatusClass(topic.status)}`}
                        >
                          {topicStatusLabel(topic.status)}
                        </span>
                      </div>
                      {topic.angle && (
                        <p className="mt-1 text-sm text-ink-500">{topic.angle}</p>
                      )}
                      <p className="mt-1 text-xs text-ink-500">
                        {formatTime(topic.created_at)}
                        {topic.project_id ? " · 已建项目" : ""}
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      {topic.project_id ? (
                        <Link
                          className="btn-secondary"
                          to={`/projects/${topic.project_id}`}
                        >
                          查看项目
                        </Link>
                      ) : (
                        canWrite && (
                          <button
                            type="button"
                            className="btn-secondary"
                            disabled={
                              promote.isPending && promote.variables === topic.id
                            }
                            onClick={() => {
                              setTopicMessage("");
                              promote.mutate(topic.id);
                            }}
                          >
                            {promote.isPending && promote.variables === topic.id
                              ? "生成中…"
                              : "生成项目草稿"}
                          </button>
                        )
                      )}
                      {canWrite && (
                        <button
                          type="button"
                          className="btn-secondary"
                          onClick={() => {
                            setTopicMessage("");
                            setConfirmTopicDeleteId("");
                            setEditing({
                              id: topic.id,
                              title: topic.title,
                              angle: topic.angle,
                              status: topic.status,
                            });
                          }}
                        >
                          编辑
                        </button>
                      )}
                      {canWrite &&
                        (confirmTopicDeleteId === topic.id ? (
                          <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-2 py-1 text-xs text-coral-600">
                            删除选题不影响已建项目
                            <button
                              type="button"
                              className="rounded bg-coral-600 px-2 py-1 font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                              disabled={deleteTopic.isPending}
                              onClick={() => deleteTopic.mutate(topic.id)}
                            >
                              {deleteTopic.isPending ? "删除中…" : "确认删除"}
                            </button>
                            <button
                              type="button"
                              className="rounded px-2 py-1 text-ink-500 hover:text-ink-900"
                              onClick={() => setConfirmTopicDeleteId("")}
                            >
                              取消
                            </button>
                          </span>
                        ) : (
                          <button
                            type="button"
                            className="rounded border border-coral-100 px-2 py-1 text-xs text-coral-600 hover:border-coral-600"
                            onClick={() => {
                              setTopicMessage("");
                              setConfirmTopicDeleteId(topic.id);
                            }}
                          >
                            删除
                          </button>
                        ))}
                    </div>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </section>
    </div>
  );
}