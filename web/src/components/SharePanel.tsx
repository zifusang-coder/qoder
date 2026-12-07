import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { api } from "../client";
import type {
  ReviewShare,
  ReviewShareCreated,
  ReviewShareList,
} from "../review";
import { errorText } from "../types";

interface Props {
  contentId: string;
  canWrite: boolean;
}

export default function SharePanel({ contentId, canWrite }: Props) {
  const qc = useQueryClient();
  const [scope, setScope] = useState("comment");
  const [days, setDays] = useState(7);
  const [copied, setCopied] = useState("");
  const [notice, setNotice] = useState("");

  const shares = useQuery({
    queryKey: ["review-shares", contentId],
    queryFn: () =>
      api<ReviewShareList>(`/contents/${contentId}/review-shares`),
  });

  const create = useMutation({
    mutationFn: () =>
      api<ReviewShareCreated>(`/contents/${contentId}/review-shares`, {
        method: "POST",
        body: JSON.stringify({ scope, expires_in_days: days }),
      }),
    onSuccess: () => {
      setNotice("");
      qc.invalidateQueries({ queryKey: ["review-shares", contentId] });
    },
  });

  const revoke = useMutation({
    mutationFn: (id: string) =>
      api<void>(`/review-shares/${id}`, { method: "DELETE" }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["review-shares", contentId] });
    },
  });

  const copy = async (share: ReviewShare) => {
    const url = `${window.location.origin}${share.path}`;
    try {
      await navigator.clipboard.writeText(url);
      setCopied(share.id);
      window.setTimeout(() => setCopied(""), 2000);
    } catch {
      setNotice(`复制失败，请手动复制：${url}`);
    }
  };

  return (
    <div className="space-y-2 rounded border border-line bg-white p-3">
      <h4 className="text-sm font-medium">免登录审稿链接</h4>
      {canWrite && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-500">
          <label>
            权限
            <select
              className="ml-1 input text-sm text-ink-900"
              value={scope}
              onChange={(event) => setScope(event.target.value)}
            >
              <option value="view">仅查看</option>
              <option value="comment">可评论</option>
            </select>
          </label>
          <label>
            有效期
            <select
              className="ml-1 input text-sm text-ink-900"
              value={days}
              onChange={(event) => setDays(Number(event.target.value))}
            >
              <option value={1}>1 天</option>
              <option value={7}>7 天</option>
              <option value={30}>30 天</option>
            </select>
          </label>
          <button
            type="button"
            className="btn-primary text-xs"
            disabled={create.isPending}
            onClick={() => create.mutate()}
          >
            {create.isPending ? "生成中…" : "生成链接"}
          </button>
        </div>
      )}
      {create.isError && (
        <p className="text-sm text-coral-600">{errorText(create.error)}</p>
      )}
      {shares.isError && (
        <p className="text-sm text-coral-600">{errorText(shares.error)}</p>
      )}
      {shares.data?.items.length === 0 && (
        <p className="text-sm text-ink-500">还没有审稿链接。</p>
      )}
      {shares.data?.items.map((share) => (
        <div
          key={share.id}
          className="flex flex-wrap items-center justify-between gap-2 rounded border border-line px-2 py-1.5 text-xs"
        >
          <span className="text-ink-500">
            {share.scope === "comment" ? "可评论" : "仅查看"} ·{" "}
            {new Date(share.expires_at).toLocaleString()} · 使用 {share.use_count} 次
            {share.revoked_at ? " · 已吊销" : share.expired ? " · 已失效" : ""}
          </span>
          <span className="flex gap-2">
            <button
              type="button"
              className="text-brand-700 disabled:opacity-50"
              disabled={share.expired || Boolean(share.revoked_at)}
              onClick={() => void copy(share)}
            >
              {copied === share.id ? "已复制" : "复制链接"}
            </button>
            {canWrite && !share.revoked_at && (
              <button
                type="button"
                className="text-coral-600"
                disabled={revoke.isPending}
                onClick={() => {
                  if (window.confirm("吊销这个审稿链接？链接将立即失效。")) {
                    revoke.mutate(share.id);
                  }
                }}
              >
                吊销
              </button>
            )}
          </span>
        </div>
      ))}
      {revoke.isError && (
        <p className="text-sm text-coral-600">{errorText(revoke.error)}</p>
      )}
      {notice && <p className="text-xs text-honey-700">{notice}</p>}
    </div>
  );
}
