import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  ASSET_KIND_LABELS,
  assetsQuery,
  type Asset,
  type AssetList,
} from "../assets";
import { api } from "../client";

interface Props {
  title: string;
  onPick: (asset: Asset) => void;
  onClose: () => void;
}

export default function AssetPicker({ title, onPick, onClose }: Props) {
  const [q, setQ] = useState("");
  const [term, setTerm] = useState("");
  const images = useQuery({
    queryKey: ["asset-picker", term],
    queryFn: () =>
      api<AssetList>(assetsQuery({ kind: "image", q: term, pageSize: 60 })),
  });

  useEffect(() => {
    const timer = window.setTimeout(() => setTerm(q.trim()), 300);
    return () => window.clearTimeout(timer);
  }, [q]);

  useEffect(() => {
    function onKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") onClose();
    }
    document.addEventListener("keydown", onKeyDown);
    return () => document.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-black/30 p-4"
      role="dialog"
      aria-modal="true"
      aria-label={title}
    >
      <div className="max-h-[80vh] w-full max-w-3xl overflow-y-auto rounded-xl bg-white p-4 shadow-xl">
        <div className="mb-3 flex items-center justify-between gap-2">
          <h2 className="font-medium">{title}</h2>
          <button type="button" className="btn-secondary text-xs" onClick={onClose}>
            关闭
          </button>
        </div>
        <input
          className="input mb-3"
          autoFocus
          aria-label="搜索素材"
          value={q}
          onChange={(e) => setQ(e.target.value)}
          placeholder="搜索素材标题或文件名"
        />
        {images.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
        {images.isError && (
          <p className="text-sm text-coral-600">素材加载失败，请稍后重试</p>
        )}
        {images.data?.items.length === 0 && (
          <p className="text-sm text-ink-500">还没有图片素材，先去素材库上传</p>
        )}
        {images.data && images.data.total > images.data.items.length && (
          <p className="mb-2 text-xs text-ink-500">
            仅显示前 {images.data.items.length} 条，输入关键词搜索更多
          </p>
        )}
        <div className="grid grid-cols-2 gap-2 sm:grid-cols-3">
          {images.data?.items.map((asset) => {
            const thumb = asset.thumb_url ?? asset.preview_url;
            return (
              <button
                key={asset.id}
                type="button"
                className="overflow-hidden rounded-lg border border-line text-left hover:border-brand-500"
                onClick={() => onPick(asset)}
              >
                {thumb ? (
                  <img
                    className="h-28 w-full object-cover"
                    src={thumb}
                    alt={asset.title}
                  />
                ) : (
                  <span className="flex h-28 items-center justify-center text-xs text-ink-500">
                    {ASSET_KIND_LABELS[asset.kind] ?? asset.kind}
                  </span>
                )}
                <span className="block truncate px-2 py-1 text-xs">{asset.title}</span>
              </button>
            );
          })}
        </div>
      </div>
    </div>
  );
}
