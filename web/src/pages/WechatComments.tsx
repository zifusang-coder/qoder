import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FormEvent, useState } from "react";
import { useAuth } from "../auth-context";
import { api } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import type { Account } from "../types";
import {
  capabilityHint,
  commentNickname,
  commentStatusLabel,
  wechatErrorText,
  type WechatArticleList,
  type WechatArticleRow,
  type WechatCommentRow,
} from "../wechatComments";

type Notice = { kind: "ok" | "error"; text: string };
type ProbeResult = { ok: boolean; text: string };

interface SyncSummary {
  articles: number;
  comments: number;
  denied: boolean;
  unsupported: number;
}

interface CommentTestResult {
  capability: string;
  ok: boolean;
}

function formatTime(value: string | null): string {
  if (!value) return "时间未知";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString("zh-CN", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function capabilityLabel(capability: string): string {
  if (capability === "available") return "留言已开通";
  if (capability === "unavailable") return "留言不可用";
  return "能力未确认";
}

function capabilityClass(capability: string): string {
  if (capability === "available") return "bg-mint-100 text-mint-700";
  if (capability === "unavailable") return "bg-coral-50 text-coral-600";
  return "bg-brand-50 text-ink-500";
}

function isHttpUrl(value: string): boolean {
  try {
    const url = new URL(value);
    return url.protocol === "http:" || url.protocol === "https:";
  } catch {
    return false;
  }
}

function syncSummaryText(result: SyncSummary): string {
  const parts = [`文章 ${result.articles} 篇`, `留言 ${result.comments} 条`];
  if (result.denied) parts.push("部分账号无接口权限");
  if (result.unsupported > 0) parts.push(`${result.unsupported} 篇缺少定位信息`);
  return `同步完成：${parts.join("，")}`;
}

export default function WechatComments() {
  const qc = useQueryClient();
  const { canWrite, isAdmin } = useAuth();
  const [selectedId, setSelectedId] = useState("");
  const [replyTo, setReplyTo] = useState("");
  const [replyText, setReplyText] = useState("");
  const [confirmDeleteId, setConfirmDeleteId] = useState("");
  const [notice, setNotice] = useState<Notice | null>(null);
  const [accountId, setAccountId] = useState("");
  const [manualTitle, setManualTitle] = useState("");
  const [manualUrl, setManualUrl] = useState("");
  const [msgDataId, setMsgDataId] = useState("");
  const [formError, setFormError] = useState("");
  const [probe, setProbe] = useState<ProbeResult | null>(null);

  const articles = useQuery({
    queryKey: ["wechat-articles"],
    queryFn: () => api<WechatArticleList>("/wechat/articles"),
  });
  const accountsQuery = useQuery({
    queryKey: ["accounts"],
    queryFn: () => api<Account[]>("/accounts"),
    enabled: isAdmin,
  });
  const wechatAccounts = (accountsQuery.data ?? []).filter(
    (account) => account.platform === "wechat",
  );
  const selectedArticle =
    articles.data?.items.find((article) => article.id === selectedId) ?? null;
  const comments = useQuery({
    queryKey: ["wechat-comments", selectedId],
    queryFn: () =>
      api<WechatCommentRow[]>(`/wechat/articles/${selectedId}/comments`),
    enabled: Boolean(selectedId),
  });
  const writeBlocked =
    selectedArticle?.comment_capability === "unavailable";

  function refresh(articleId: string) {
    qc.invalidateQueries({ queryKey: ["wechat-articles"] });
    if (articleId) {
      qc.invalidateQueries({ queryKey: ["wechat-comments", articleId] });
    }
  }

  function selectArticle(articleId: string) {
    setSelectedId(articleId);
    setReplyTo("");
    setReplyText("");
    setConfirmDeleteId("");
    setNotice(null);
  }

  const syncArticle = useMutation({
    mutationFn: (articleId: string) =>
      api<SyncSummary>("/wechat/articles/sync", {
        method: "POST",
        body: JSON.stringify({ article_id: articleId }),
      }),
    onSuccess: (result, articleId) => {
      setNotice({ kind: "ok", text: syncSummaryText(result) });
      refresh(articleId);
    },
    onError: (err) => setNotice({ kind: "error", text: wechatErrorText(err) }),
  });

  const reply = useMutation({
    mutationFn: (payload: { id: string; content: string }) =>
      api<WechatCommentRow>(`/wechat/comments/${payload.id}/reply`, {
        method: "POST",
        body: JSON.stringify({ content: payload.content }),
      }),
    onSuccess: (updated) => {
      setReplyTo("");
      setReplyText("");
      setNotice({ kind: "ok", text: "回复已提交" });
      refresh(updated.article_id);
    },
    onError: (err) => setNotice({ kind: "error", text: wechatErrorText(err) }),
  });

  const elect = useMutation({
    mutationFn: (payload: { comment: WechatCommentRow; elected: boolean }) =>
      api<WechatCommentRow>(`/wechat/comments/${payload.comment.id}/elect`, {
        method: "POST",
        body: JSON.stringify({ elected: payload.elected }),
      }),
    onSuccess: (updated, payload) => {
      setNotice({
        kind: "ok",
        text: payload.elected ? "已设为精选" : "已取消精选",
      });
      refresh(updated.article_id);
    },
    onError: (err) => setNotice({ kind: "error", text: wechatErrorText(err) }),
  });

  const remove = useMutation({
    mutationFn: (comment: WechatCommentRow) =>
      api<void>(`/wechat/comments/${comment.id}/delete`, { method: "POST" }),
    onSuccess: (_result, comment) => {
      setConfirmDeleteId("");
      setNotice({ kind: "ok", text: "留言已删除" });
      refresh(comment.article_id);
    },
    onError: (err) => setNotice({ kind: "error", text: wechatErrorText(err) }),
  });

  const toggleSwitch = useMutation({
    mutationFn: (payload: { articleId: string; open: boolean }) =>
      api<WechatArticleRow>(
        `/wechat/articles/${payload.articleId}/comment-switch`,
        {
          method: "POST",
          body: JSON.stringify({ open: payload.open }),
        },
      ),
    onSuccess: (updated, payload) => {
      setNotice({
        kind: "ok",
        text: payload.open ? "已开启文章留言" : "已关闭文章留言",
      });
      refresh(updated.id);
    },
    onError: (err) => setNotice({ kind: "error", text: wechatErrorText(err) }),
  });

  const manualSync = useMutation({
    mutationFn: (payload: {
      account_id: string;
      title: string;
      article_url: string;
      msg_data_id?: string;
    }) =>
      api<SyncSummary>("/wechat/articles/sync", {
        method: "POST",
        body: JSON.stringify(payload),
      }),
    onSuccess: (result) => {
      setManualTitle("");
      setManualUrl("");
      setMsgDataId("");
      setFormError("");
      setNotice({ kind: "ok", text: syncSummaryText(result) });
      qc.invalidateQueries({ queryKey: ["wechat-articles"] });
      qc.invalidateQueries({ queryKey: ["wechat-comments"] });
    },
    onError: (err) => setFormError(wechatErrorText(err)),
  });

  const probeCapability = useMutation({
    mutationFn: () =>
      api<CommentTestResult>("/wechat/comment-test", { method: "POST" }),
    onSuccess: (result) => {
      setProbe({
        ok: result.ok,
        text: `${capabilityHint(result.capability)}${
          result.ok ? "" : "（探测未通过）"
        }`,
      });
    },
    onError: (err) => setProbe({ ok: false, text: wechatErrorText(err) }),
  });

  function submitReply(event: FormEvent, comment: WechatCommentRow) {
    event.preventDefault();
    const content = replyText.trim();
    if (!content) {
      setNotice({ kind: "error", text: "回复内容不能为空" });
      return;
    }
    if (content.length > 600) {
      setNotice({ kind: "error", text: "回复不能超过 600 字" });
      return;
    }
    setNotice(null);
    reply.mutate({ id: comment.id, content });
  }

  function submitManual(event: FormEvent) {
    event.preventDefault();
    setFormError("");
    if (!accountId) {
      setFormError("请选择公众号账号");
      return;
    }
    const title = manualTitle.trim();
    if (!title) {
      setFormError("请填写文章标题");
      return;
    }
    const url = manualUrl.trim();
    if (!isHttpUrl(url)) {
      setFormError("文章链接需以 http:// 或 https:// 开头");
      return;
    }
    const msgData = msgDataId.trim();
    manualSync.mutate({
      account_id: accountId,
      title,
      article_url: url,
      ...(msgData ? { msg_data_id: msgData } : {}),
    });
  }

  const articleItems = articles.data?.items ?? [];
  const commentItems = comments.data ?? [];
  const switchPendingFor = (articleId: string) =>
    toggleSwitch.isPending && toggleSwitch.variables?.articleId === articleId;

  return (
    <section className="mx-auto max-w-5xl space-y-4">
      <div>
        <h1 className="text-xl font-semibold">公众号留言</h1>
        <p className="mt-1 text-sm text-ink-500">
          同步近 30 天文章留言；写操作需编辑角色
        </p>
        {!canWrite && (
          <p className="mt-1 text-xs text-ink-500">
            只读角色可以浏览留言，回复、精选与删除需要编辑权限。
          </p>
        )}
      </div>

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

      <div className="space-y-3 card p-6">
        <div className="flex flex-wrap items-baseline justify-between gap-2">
          <h2 className="font-medium">文章</h2>
          <span className="text-xs text-ink-500">近 30 天同步范围</span>
        </div>
        {articles.isLoading && (
          <p className="text-sm text-ink-500">加载中…</p>
        )}
        {articles.isError && (
          <InlineError>{wechatErrorText(articles.error)}</InlineError>
        )}
        {articles.isSuccess && articleItems.length === 0 && (
          <EmptyState
            title="还没有公众号文章"
            hint={
              isAdmin
                ? "先在下方手动关联文章，或发布文章后同步近 30 天文章"
                : "管理员同步文章后，这里会展示留言"
            }
          />
        )}
        {articles.isSuccess && articleItems.length > 0 && !selectedArticle && (
          <p className="text-sm text-ink-500">选择一篇文章查看留言</p>
        )}
        <ul className="space-y-2">
          {articleItems.map((article) => {
            const active = article.id === selectedId;
            return (
              <li
                key={article.id}
                className={`rounded border p-3 text-sm ${
                  active
                    ? "border-brand-300 bg-brand-50/40"
                    : "border-line bg-white"
                }`}
              >
                <div className="flex flex-wrap items-start justify-between gap-2">
                  <button
                    type="button"
                    className="min-w-0 flex-1 text-left"
                    onClick={() => selectArticle(article.id)}
                  >
                    <span className="block font-medium text-ink-900">
                      {article.title || "未命名文章"}
                    </span>
                    <span className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-500">
                      <span>
                        {article.published_at
                          ? `发布于 ${formatTime(article.published_at)}`
                          : "发布时间未知"}
                      </span>
                      <span>{article.comment_count} 条留言</span>
                      {article.synced_at && (
                        <span>同步于 {formatTime(article.synced_at)}</span>
                      )}
                    </span>
                  </button>
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className={`badge ${capabilityClass(article.comment_capability)}`}
                      title={capabilityHint(article.comment_capability)}
                    >
                      {capabilityLabel(article.comment_capability)}
                    </span>
                    {article.article_url.startsWith("http") && (
                      <a
                        className="text-xs text-brand-700 hover:underline"
                        href={article.article_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        原文
                      </a>
                    )}
                    {isAdmin && (
                      <button
                        type="button"
                        className="btn-secondary text-xs"
                        disabled={
                          syncArticle.isPending &&
                          syncArticle.variables === article.id
                        }
                        onClick={() => {
                          setNotice(null);
                          syncArticle.mutate(article.id);
                        }}
                      >
                        {syncArticle.isPending &&
                        syncArticle.variables === article.id
                          ? "同步中…"
                          : "同步"}
                      </button>
                    )}
                  </div>
                </div>
                {article.comment_capability === "unavailable" && (
                  <p className="mt-2 text-xs text-coral-600">
                    {capabilityHint(article.comment_capability)}
                  </p>
                )}
              </li>
            );
          })}
        </ul>
      </div>

      {selectedArticle && (
        <div className="space-y-3 card p-6">
          <div className="flex flex-wrap items-start justify-between gap-2">
            <div className="min-w-0">
              <h2 className="font-medium">
                {selectedArticle.title || "未命名文章"}
              </h2>
              <p className="mt-1 flex flex-wrap gap-x-3 gap-y-1 text-xs text-ink-500">
                <span>{selectedArticle.comment_count} 条留言</span>
                <span>
                  {selectedArticle.published_at
                    ? `发布于 ${formatTime(selectedArticle.published_at)}`
                    : "发布时间未知"}
                </span>
                <span className="text-ink-500">
                  {capabilityLabel(selectedArticle.comment_capability)}
                </span>
              </p>
            </div>
            {canWrite && (
              <div className="flex flex-wrap items-center gap-2">
                <span className="text-xs text-ink-500">文章留言开关</span>
                <button
                  type="button"
                  className="btn-secondary text-xs"
                  disabled={
                    writeBlocked || switchPendingFor(selectedArticle.id)
                  }
                  onClick={() => {
                    setNotice(null);
                    toggleSwitch.mutate({
                      articleId: selectedArticle.id,
                      open: true,
                    });
                  }}
                >
                  开启留言
                </button>
                <button
                  type="button"
                  className="btn-secondary text-xs"
                  disabled={
                    writeBlocked || switchPendingFor(selectedArticle.id)
                  }
                  onClick={() => {
                    setNotice(null);
                    toggleSwitch.mutate({
                      articleId: selectedArticle.id,
                      open: false,
                    });
                  }}
                >
                  关闭留言
                </button>
              </div>
            )}
          </div>

          {selectedArticle.comment_capability === "unavailable" && (
            <InlineError>
              {capabilityHint(selectedArticle.comment_capability)}
            </InlineError>
          )}

          {comments.isLoading && (
            <p className="text-sm text-ink-500">加载留言中…</p>
          )}
          {comments.isError && (
            <InlineError>{wechatErrorText(comments.error)}</InlineError>
          )}
          {comments.isSuccess && commentItems.length === 0 && (
            <EmptyState
              title="还没有留言"
              hint="读者留言后同步文章即可在这里查看"
            />
          )}
          <ul className="space-y-2">
            {commentItems.map((comment) => {
              const removePending =
                remove.isPending && remove.variables?.id === comment.id;
              const electPending =
                elect.isPending && elect.variables?.comment.id === comment.id;
              return (
                <li
                  key={comment.id}
                  className="rounded border border-line bg-white p-3 text-sm"
                >
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="font-medium">
                      {commentNickname(comment.nickname)}
                    </span>
                    <span
                      className={`badge ${
                        comment.is_elected
                          ? "bg-mint-100 text-mint-700"
                          : "bg-brand-50 text-ink-500"
                      }`}
                    >
                      {commentStatusLabel(comment.is_elected)}
                    </span>
                    <span className="text-xs text-ink-500">
                      {formatTime(comment.platform_created_at)}
                    </span>
                  </div>
                  <p className="mt-2 whitespace-pre-wrap text-ink-900">
                    {comment.content}
                  </p>
                  {comment.reply_content && (
                    <p className="mt-2 whitespace-pre-wrap rounded bg-brand-50/60 px-2 py-1 text-xs text-ink-700">
                      回复：{comment.reply_content}
                      {comment.reply_at
                        ? ` · ${formatTime(comment.reply_at)}`
                        : ""}
                    </p>
                  )}

                  {canWrite && !writeBlocked && (
                    <div className="mt-2 flex flex-wrap items-center gap-2">
                      <button
                        type="button"
                        className="btn-secondary text-xs"
                        onClick={() => {
                          setConfirmDeleteId("");
                          setReplyTo((prev) =>
                            prev === comment.id ? "" : comment.id,
                          );
                          setReplyText("");
                          setNotice(null);
                        }}
                      >
                        回复
                      </button>
                      <button
                        type="button"
                        className="btn-secondary text-xs"
                        disabled={electPending}
                        onClick={() => {
                          setNotice(null);
                          elect.mutate({
                            comment,
                            elected: !comment.is_elected,
                          });
                        }}
                      >
                        {electPending
                          ? "处理中…"
                          : comment.is_elected
                            ? "取消精选"
                            : "设为精选"}
                      </button>
                      {confirmDeleteId === comment.id ? (
                        <span className="flex flex-wrap items-center gap-2 rounded border border-coral-100 px-2 py-1 text-xs text-coral-600">
                          删除后不可恢复
                          <button
                            type="button"
                            className="rounded bg-coral-600 px-2 py-1 font-medium text-white hover:bg-coral-700 disabled:opacity-50"
                            disabled={removePending}
                            onClick={() => remove.mutate(comment)}
                          >
                            {removePending ? "删除中…" : "确认删除"}
                          </button>
                          <button
                            type="button"
                            className="rounded px-2 py-1 text-ink-500 hover:text-ink-900"
                            onClick={() => setConfirmDeleteId("")}
                          >
                            取消
                          </button>
                        </span>
                      ) : (
                        <button
                          type="button"
                          className="rounded border border-coral-100 px-2 py-1 text-xs text-coral-600 hover:border-coral-600"
                          onClick={() => {
                            setReplyTo("");
                            setReplyText("");
                            setConfirmDeleteId(comment.id);
                            setNotice(null);
                          }}
                        >
                          删除
                        </button>
                      )}
                    </div>
                  )}
                  {canWrite && writeBlocked && (
                    <p className="mt-2 text-xs text-ink-500">
                      留言能力不可用，暂时不能回复或调整该文章留言。
                    </p>
                  )}

                  {replyTo === comment.id && (
                    <form
                      className="mt-2 space-y-2"
                      onSubmit={(event) => submitReply(event, comment)}
                    >
                      <textarea
                        className="input min-h-20 text-ink-900"
                        maxLength={600}
                        value={replyText}
                        disabled={reply.isPending}
                        onChange={(event) => setReplyText(event.target.value)}
                        placeholder="回复读者，最多 600 字"
                      />
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-xs text-ink-500">
                          {replyText.trim().length}/600
                        </span>
                        <button
                          className="btn-primary text-xs"
                          disabled={reply.isPending || !replyText.trim()}
                        >
                          {reply.isPending ? "提交中…" : "提交回复"}
                        </button>
                        <button
                          type="button"
                          className="btn-secondary text-xs"
                          disabled={reply.isPending}
                          onClick={() => {
                            setReplyTo("");
                            setReplyText("");
                          }}
                        >
                          取消
                        </button>
                      </div>
                    </form>
                  )}
                </li>
              );
            })}
          </ul>
        </div>
      )}

      {isAdmin && (
        <div className="space-y-3 card p-6">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <h2 className="font-medium">手动关联文章</h2>
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                className="btn-secondary text-xs"
                disabled={probeCapability.isPending}
                onClick={() => {
                  setProbe(null);
                  probeCapability.mutate();
                }}
              >
                {probeCapability.isPending ? "检测中…" : "检测留言能力"}
              </button>
              {probe && (
                <span
                  className={
                    probe.ok
                      ? "text-xs text-brand-600"
                      : "text-xs text-coral-600"
                  }
                >
                  {probe.text}
                </span>
              )}
            </div>
          </div>
          <p className="text-xs text-ink-500">
            手动关联用于没有被自动收录的已发布文章，需要公众号账号与文章链接。
          </p>
          <form className="space-y-2" onSubmit={submitManual}>
            <label className="block space-y-1 text-xs text-ink-500">
              <span>公众号账号</span>
              <select
                className="input text-ink-900"
                value={accountId}
                onChange={(event) => setAccountId(event.target.value)}
                disabled={accountsQuery.isLoading}
              >
                <option value="">
                  {accountsQuery.isLoading ? "加载账号中…" : "选择账号"}
                </option>
                {wechatAccounts.map((account) => (
                  <option key={account.id} value={account.id}>
                    {account.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="block space-y-1 text-xs text-ink-500">
              <span>文章标题</span>
              <input
                className="input text-ink-900"
                maxLength={300}
                value={manualTitle}
                onChange={(event) => setManualTitle(event.target.value)}
                placeholder="与公众号后台一致的标题"
              />
            </label>
            <label className="block space-y-1 text-xs text-ink-500">
              <span>文章链接</span>
              <input
                className="input text-ink-900"
                maxLength={1000}
                value={manualUrl}
                onChange={(event) => setManualUrl(event.target.value)}
                placeholder="https://mp.weixin.qq.com/s/..."
              />
            </label>
            <label className="block space-y-1 text-xs text-ink-500">
              <span>msg_data_id（可选）</span>
              <input
                className="input text-ink-900"
                maxLength={100}
                value={msgDataId}
                onChange={(event) => setMsgDataId(event.target.value)}
                placeholder="留言定位信息，留空则尝试自动解析"
              />
            </label>
            {formError && <p className="text-sm text-coral-600">{formError}</p>}
            <button
              className="btn-primary text-xs"
              disabled={manualSync.isPending || accountsQuery.isLoading}
            >
              {manualSync.isPending ? "关联中…" : "关联并同步"}
            </button>
          </form>
          {accountsQuery.isError && (
            <InlineError>{wechatErrorText(accountsQuery.error)}</InlineError>
          )}
          {accountsQuery.isSuccess && wechatAccounts.length === 0 && (
            <p className="text-xs text-ink-500">
              还没有公众号账号，请先在「发布账号」中添加。
            </p>
          )}
        </div>
      )}
    </section>
  );
}
