import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api } from "../client";
import {
  groupThreads,
  nextStatuses,
  unresolvedCount,
  type AnchorStatus,
  type CommentItem,
  type CommentList,
} from "../review";
import {
  contentStatusLabel,
  errorText,
  type Content,
  type VersionList,
} from "../types";
import AnchoredBody from "./AnchoredBody";
import SharePanel from "./SharePanel";
import VersionDiffView from "./VersionDiffView";

interface Props {
  content: Content;
  canWrite: boolean;
}

const STATUS_ACTION_LABELS: Record<string, string> = {
  in_review: "提交审稿",
  approved: "标记通过",
};

const ANCHOR_STATUS_LABELS: Record<AnchorStatus, string> = {
  exact: "精确",
  shifted: "已偏移",
  moved: "已移动",
  lost: "无法定位",
};

export default function ReviewWorkspace({ content, canWrite }: Props) {
  const qc = useQueryClient();
  const [version, setVersion] = useState<number | null>(null);
  const [selectedComment, setSelectedComment] = useState("");
  const [range, setRange] = useState<{ start: number; end: number } | null>(null);
  const [draft, setDraft] = useState("");
  const [replyTo, setReplyTo] = useState<CommentItem | null>(null);
  const [showResolved, setShowResolved] = useState(false);

  const versions = useQuery({
    queryKey: ["versions", content.id],
    queryFn: () => api<VersionList>(`/contents/${content.id}/versions`),
  });

  useEffect(() => {
    if (version === null && versions.data?.items.length) {
      setVersion(versions.data.items[0].version);
    }
  }, [version, versions.data]);

  const activeVersion = version ?? content.current_version;
  const comments = useQuery({
    queryKey: ["comments", content.id, activeVersion],
    queryFn: () =>
      api<CommentList>(
        `/contents/${content.id}/comments?version=${activeVersion}`,
      ),
    enabled: activeVersion > 0,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["comments", content.id] });
    qc.invalidateQueries({ queryKey: ["contents", content.project_id] });
  };

  const create = useMutation({
    mutationFn: () =>
      api<CommentItem>(`/contents/${content.id}/comments`, {
        method: "POST",
        body: JSON.stringify({
          body: draft,
          version: activeVersion,
          parent_id: replyTo?.id ?? undefined,
          anchor: replyTo ? undefined : range ?? undefined,
        }),
      }),
    onSuccess: () => {
      setDraft("");
      setRange(null);
      setReplyTo(null);
      invalidate();
    },
  });

  const resolve = useMutation({
    mutationFn: (item: CommentItem) =>
      api<CommentItem>(`/comments/${item.id}`, {
        method: "PATCH",
        body: JSON.stringify({ resolved: item.resolved_at === null }),
      }),
    onSuccess: invalidate,
  });

  const remove = useMutation({
    mutationFn: (id: string) => api<void>(`/comments/${id}`, { method: "DELETE" }),
    onSuccess: invalidate,
  });

  const transition = useMutation({
    mutationFn: (status: string) =>
      api<Content>(`/contents/${content.id}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status }),
      }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["contents", content.project_id] });
    },
  });

  const items = comments.data?.items ?? [];
  const threads = groupThreads(items);
  const pending = unresolvedCount(items);
  const body =
    versions.data?.items.find((item) => item.version === activeVersion)?.body ??
    "";

  return (
    <div className="mt-4 space-y-3 border-t border-line pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-ink-500">审稿状态</span>
          <span className="badge bg-brand-50 text-brand-700">
            {contentStatusLabel(content.status)}
          </span>
          <span className="text-xs text-ink-500">{pending} 条待处理评论</span>
        </div>
        <div className="flex flex-wrap gap-2">
          {nextStatuses(content.status).map((status) => (
            <button
              key={status}
              type="button"
              className="btn-secondary text-xs"
              disabled={!canWrite || transition.isPending}
              onClick={() => transition.mutate(status)}
              title={!canWrite ? "只读成员不能修改审稿状态" : undefined}
            >
              {STATUS_ACTION_LABELS[status] ?? status}
            </button>
          ))}
        </div>
      </div>
      {transition.isError && (
        <p className="text-sm text-coral-600">{errorText(transition.error)}</p>
      )}

      <div className="flex flex-wrap items-center gap-3">
        <label className="text-xs text-ink-500">
          查看版本
          <select
            className="ml-2 input text-sm text-ink-900"
            value={activeVersion}
            onChange={(event) => {
              setVersion(Number(event.target.value));
              setRange(null);
              setReplyTo(null);
            }}
          >
            {(versions.data?.items ?? []).map((item) => (
              <option key={item.id} value={item.version}>
                v{item.version}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-1 text-xs text-ink-500">
          <input
            type="checkbox"
            checked={showResolved}
            onChange={(event) => setShowResolved(event.target.checked)}
          />
          显示已解决
        </label>
      </div>

      {comments.isLoading && <p className="text-sm text-ink-500">评论加载中…</p>}
      {comments.isError && (
        <p className="text-sm text-coral-600">{errorText(comments.error)}</p>
      )}
      {activeVersion > 0 ? (
        <AnchoredBody
          body={body}
          comments={items}
          selectedId={selectedComment}
          onSelect={setSelectedComment}
          onSelectText={setRange}
        />
      ) : (
        <p className="text-sm text-ink-500">内容还没有版本，无法审稿。</p>
      )}
      {range && !replyTo && (
        <p className="text-xs text-brand-700">
          已选中第 {range.start}–{range.end} 字，可添加行内评论。
        </p>
      )}

      <VersionDiffView contentId={content.id} versions={versions.data?.items ?? []} />
      <SharePanel contentId={content.id} canWrite={canWrite} />

      <div className="space-y-2 rounded border border-line bg-white p-3">
        {replyTo && (
          <p className="text-xs text-ink-500">
            回复 {replyTo.author_name}
            <button
              type="button"
              className="ml-2 text-brand-700"
              onClick={() => setReplyTo(null)}
            >
              取消回复
            </button>
          </p>
        )}
        <textarea
          className="input min-h-20 text-sm text-ink-900"
          maxLength={2000}
          value={draft}
          onChange={(event) => setDraft(event.target.value)}
          placeholder={range ? "针对选中文字写评论…" : "写评论或回复…"}
        />
        <div className="flex items-center justify-between gap-2">
          <span className="text-xs text-ink-500">{draft.length}/2000</span>
          <button
            type="button"
            className="btn-primary text-xs"
            disabled={!canWrite || !draft.trim() || create.isPending || activeVersion < 1}
            onClick={() => create.mutate()}
          >
            {create.isPending ? "提交中…" : replyTo ? "发送回复" : "添加评论"}
          </button>
        </div>
        {create.isError && (
          <p className="text-sm text-coral-600">{errorText(create.error)}</p>
        )}
      </div>

      {(resolve.isError || remove.isError) && (
        <p className="text-sm text-coral-600">
          操作失败：{errorText(resolve.isError ? resolve.error : remove.error)}
        </p>
      )}

      <div className="space-y-2">
        {threads
          .filter(
            (thread) =>
              showResolved ||
              thread.comment.resolved_at === null ||
              thread.replies.some((item) => item.resolved_at === null),
          )
          .map((thread) => (
            <div key={thread.comment.id} className="rounded border border-line bg-white p-3">
              <CommentRow
                item={thread.comment}
                selected={selectedComment === thread.comment.id}
                onSelect={() => setSelectedComment(thread.comment.id)}
                onReply={() => {
                  setReplyTo(thread.comment);
                  setRange(null);
                }}
                onResolve={() => resolve.mutate(thread.comment)}
                onDelete={() => remove.mutate(thread.comment.id)}
                canWrite={canWrite}
              />
              {thread.replies.map((reply) => (
                <div key={reply.id} className="mt-2 border-l-2 border-line pl-3">
                  <CommentRow
                    item={reply}
                    selected={selectedComment === reply.id}
                    onSelect={() => setSelectedComment(reply.id)}
                    onResolve={() => resolve.mutate(reply)}
                    onDelete={() => remove.mutate(reply.id)}
                    canWrite={canWrite}
                  />
                </div>
              ))}
            </div>
          ))}
        {threads.length === 0 && !comments.isLoading && (
          <p className="text-sm text-ink-500">还没有评论。</p>
        )}
      </div>
    </div>
  );
}

function CommentRow({
  item,
  selected,
  onSelect,
  onReply,
  onResolve,
  onDelete,
  canWrite,
}: {
  item: CommentItem;
  selected: boolean;
  onSelect: () => void;
  onReply?: () => void;
  onResolve: () => void;
  onDelete: () => void;
  canWrite: boolean;
}) {
  return (
    <div className={selected ? "rounded bg-brand-50/60 p-2" : "p-2"}>
      <button type="button" className="text-left" onClick={onSelect}>
        <p className="text-xs text-ink-500">
          {item.author_name}
          {item.is_guest && (
            <span className="badge ml-1 bg-line text-ink-500">访客</span>
          )}{" "}
          · v{item.version} · 锚点 {ANCHOR_STATUS_LABELS[item.anchor_status]}
          {item.resolved_at ? " · 已解决" : ""}
        </p>
        <p className="mt-1 whitespace-pre-wrap text-sm text-ink-700">{item.body}</p>
      </button>
      {canWrite && (
        <div className="mt-1 flex flex-wrap gap-3 text-xs">
          {onReply && (
            <button type="button" className="text-brand-700" onClick={onReply}>
              回复
            </button>
          )}
          <button type="button" className="text-ink-500" onClick={onResolve}>
            {item.resolved_at ? "重新打开" : "标记解决"}
          </button>
          <button type="button" className="text-coral-600" onClick={onDelete}>
            删除
          </button>
        </div>
      )}
    </div>
  );
}
