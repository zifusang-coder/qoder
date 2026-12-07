import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { api, ApiError } from "../client";
import {
  applyImageFiles,
  groupThreads,
  unresolvedCount,
  type CommentItem,
  type PublicReview,
} from "../review";
import { errorText } from "../types";
import { markdownToWechat } from "../wechat";

export default function Review() {
  const { token = "" } = useParams();
  const qc = useQueryClient();
  const [nickname, setNickname] = useState("");
  const [body, setBody] = useState("");
  const [showResolved, setShowResolved] = useState(false);

  useEffect(() => {
    const previousTitle = document.title;
    // Track each tag we touch against its prior content; null means the tag
    // did not exist before and should be removed again on unmount.
    const previousMetas = new Map<HTMLMetaElement, string | null>();
    const setMeta = (name: string, content: string) => {
      let meta = document.querySelector<HTMLMetaElement>(
        `meta[name="${name}"]`,
      );
      if (meta) {
        previousMetas.set(meta, meta.getAttribute("content"));
      } else {
        meta = document.createElement("meta");
        meta.setAttribute("name", name);
        previousMetas.set(meta, null);
        document.head.appendChild(meta);
      }
      meta.setAttribute("content", content);
    };
    document.title = "内容审稿";
    setMeta("referrer", "no-referrer");
    setMeta("robots", "noindex, nofollow");
    return () => {
      document.title = previousTitle;
      previousMetas.forEach((content, meta) => {
        if (content === null) meta.remove();
        else meta.setAttribute("content", content);
      });
    };
  }, []);

  const review = useQuery({
    queryKey: ["public-review", token],
    queryFn: () =>
      api<PublicReview>(`/public/review/${encodeURIComponent(token)}`),
    retry: false,
  });

  const submit = useMutation({
    mutationFn: () =>
      api<CommentItem>(
        `/public/review/${encodeURIComponent(token)}/comments`,
        {
          method: "POST",
          body: JSON.stringify({ author_name: nickname, body }),
        },
      ),
    onSuccess: () => {
      setBody("");
      qc.invalidateQueries({ queryKey: ["public-review", token] });
    },
  });

  if (review.isLoading && review.data === undefined) {
    return <main className="p-8 text-center text-sm text-ink-500">加载中…</main>;
  }

  if (review.isError && review.data === undefined) {
    const error = review.error;
    const expired =
      error instanceof ApiError &&
      (error.status === 410 || error.code === "review_share_expired");
    const missing =
      error instanceof ApiError &&
      (error.status === 404 || error.code === "review_share_not_found");
    const heading = expired
      ? "链接已过期"
      : missing
        ? "链接不存在"
        : "无法打开审稿链接";
    const message = expired
      ? "审稿链接已过期或被吊销，请联系内容负责人重新生成。"
      : missing
        ? "该审稿链接不存在或已失效，请联系内容负责人确认。"
        : errorText(error);
    return (
      <main className="mx-auto max-w-3xl space-y-4 p-6">
        <h1 className="text-xl font-semibold">{heading}</h1>
        <p className="text-sm text-ink-700">{message}</p>
        <Link className="text-sm text-brand-700" to="/login">
          返回登录
        </Link>
      </main>
    );
  }

  const data = review.data;
  if (!data) {
    return (
      <main className="p-8 text-center text-sm text-ink-500">加载中…</main>
    );
  }
  const items = data.comments.items;
  const threads = groupThreads(items).filter(
    (thread) =>
      showResolved ||
      thread.comment.resolved_at === null ||
      thread.replies.some((reply) => reply.resolved_at === null),
  );
  const html = markdownToWechat(applyImageFiles(data.body, data.files));

  return (
    <main className="mx-auto max-w-3xl space-y-4 p-4 sm:p-6">
      {review.isError && (
        <p className="rounded-md bg-honey-50 px-3 py-2 text-xs text-ink-700">
          内容刷新失败，显示的是上次加载的结果。
        </p>
      )}
      <header className="space-y-1">
        <p className="text-xs text-ink-500">
          审稿链接 · {data.share_scope === "comment" ? "可评论" : "仅查看"}
        </p>
        <h1 className="text-xl font-semibold">{data.title || "未命名内容"}</h1>
        <p className="text-xs text-ink-500">
          第 v{data.version} 版 · {unresolvedCount(items)} 条待处理评论
        </p>
      </header>

      <article
        className="card prose-sm max-w-none p-4"
        dangerouslySetInnerHTML={{ __html: html }}
      />

      <section className="space-y-2">
        <div className="flex items-center justify-between">
          <h2 className="font-medium">评论</h2>
          <label className="flex items-center gap-1 text-xs text-ink-500">
            <input
              type="checkbox"
              checked={showResolved}
              onChange={(event) => setShowResolved(event.target.checked)}
            />
            显示已解决
          </label>
        </div>
        {threads.length === 0 && (
          <p className="text-sm text-ink-500">还没有评论。</p>
        )}
        {threads.map((thread) => (
          <div key={thread.comment.id} className="card p-3">
            <CommentBlock item={thread.comment} />
            {thread.replies.map((reply) => (
              <div key={reply.id} className="mt-2 border-l-2 border-line pl-3">
                <CommentBlock item={reply} />
              </div>
            ))}
          </div>
        ))}
      </section>

      {data.can_comment && (
        <section className="card space-y-2 p-4">
          <h2 className="font-medium">添加评论</h2>
          <input
            className="input text-sm text-ink-900"
            maxLength={40}
            value={nickname}
            onChange={(event) => setNickname(event.target.value)}
            placeholder="你的昵称（必填，最多 40 字）"
          />
          <textarea
            className="input min-h-24 text-sm text-ink-900"
            maxLength={2000}
            value={body}
            onChange={(event) => setBody(event.target.value)}
            placeholder="写下你的意见…"
          />
          <div className="flex items-center justify-between">
            <span className="text-xs text-ink-500">{body.length}/2000</span>
            <button
              type="button"
              className="btn-primary text-sm"
              disabled={
                submit.isPending || !nickname.trim() || !body.trim()
              }
              onClick={() => submit.mutate()}
            >
              {submit.isPending ? "提交中…" : "提交评论"}
            </button>
          </div>
          {submit.isError && (
            <p className="text-sm text-coral-600">{errorText(submit.error)}</p>
          )}
        </section>
      )}
    </main>
  );
}

function CommentBlock({ item }: { item: CommentItem }) {
  return (
    <div>
      <p className="text-xs text-ink-500">
        {item.author_name}
        {item.is_guest ? " · 访客" : ""} ·{" "}
        {new Date(item.created_at).toLocaleString()}
        {item.resolved_at ? " · 已解决" : ""}
      </p>
      <p className="mt-1 whitespace-pre-wrap text-sm text-ink-700">{item.body}</p>
    </div>
  );
}
