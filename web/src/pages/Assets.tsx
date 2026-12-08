import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChangeEvent, useState } from "react";
import {
  ASSET_KIND_LABELS,
  assetRef,
  assetsQuery,
  formatAssetSize,
  type Asset,
  type AssetList,
  type AssetRefUsage,
  type AssetUsage,
} from "../assets";
import { useAuth } from "../auth-context";
import { api, fetchBlob } from "../client";
import EmptyState, { InlineError } from "../components/EmptyState";
import { errorText } from "../types";

type Notice = { kind: "ok" | "error"; text: string };

export default function Assets() {
  const qc = useQueryClient();
  const { canWrite } = useAuth();
  const [kind, setKind] = useState("");
  const [tag, setTag] = useState("");
  const [q, setQ] = useState("");
  const [sort, setSort] = useState("created_desc");
  const [page, setPage] = useState(1);
  const [selectedAsset, setSelectedAsset] = useState<Asset | null>(null);
  const [uploading, setUploading] = useState(0);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [copied, setCopied] = useState("");
  const [confirmDelete, setConfirmDelete] = useState("");
  const [editTitle, setEditTitle] = useState("");
  const [editTags, setEditTags] = useState("");

  const selected = selectedAsset?.id ?? "";

  const list = useQuery({
    queryKey: ["assets", kind, tag, q, sort, page],
    queryFn: () => api<AssetList>(assetsQuery({ kind, tag, q, sort, page })),
  });
  const usage = useQuery({
    queryKey: ["asset-usage"],
    queryFn: () => api<AssetUsage>("/assets/usage"),
  });
  const refs = useQuery({
    queryKey: ["asset-refs", selected],
    queryFn: () => api<AssetRefUsage>(`/assets/${selected}/usage`),
    enabled: Boolean(selected),
  });

  const update = useMutation({
    mutationFn: (payload: { title: string; tags: string[] }) =>
      api<Asset>(`/assets/${selected}`, {
        method: "PATCH",
        body: JSON.stringify(payload),
      }),
    onSuccess: (asset) => {
      setSelectedAsset(asset);
      setNotice({ kind: "ok", text: "素材信息已保存" });
      qc.invalidateQueries({ queryKey: ["assets"] });
      qc.invalidateQueries({ queryKey: ["asset-refs", selected] });
    },
    onError: (err) => setNotice({ kind: "error", text: errorText(err) }),
  });

  const remove = useMutation({
    mutationFn: () =>
      api<void>(`/assets/${selected}`, { method: "DELETE" }),
    onSuccess: () => {
      if (list.data && list.data.items.length <= 1 && page > 1) {
        setPage((n) => Math.max(1, n - 1));
      }
      setNotice({ kind: "ok", text: "已删除（物理文件保留）" });
      setSelectedAsset(null);
      setConfirmDelete("");
      qc.invalidateQueries({ queryKey: ["assets"] });
      qc.invalidateQueries({ queryKey: ["asset-usage"] });
    },
    onError: (err) => setNotice({ kind: "error", text: errorText(err) }),
  });

  const current = selectedAsset;
  const usageCount = refs.data?.contents.length ?? 0;

  function openDetail(asset: Asset) {
    setSelectedAsset(asset);
    setEditTitle(asset.title);
    setEditTags(asset.tags.join(" "));
    setConfirmDelete("");
  }

  async function uploadFiles(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    event.target.value = "";
    if (!files.length) return;
    setNotice(null);
    const failures: string[] = [];
    let done = 0;
    for (const file of files) {
      setUploading((n) => n + 1);
      try {
        const form = new FormData();
        form.append("file", file);
        await api<Asset>("/assets", { method: "POST", body: form });
        done += 1;
      } catch (err) {
        failures.push(`${file.name}：${errorText(err)}`);
      } finally {
        setUploading((n) => n - 1);
      }
    }
    qc.invalidateQueries({ queryKey: ["assets"] });
    qc.invalidateQueries({ queryKey: ["asset-usage"] });
    setNotice(
      failures.length
        ? { kind: "error", text: failures.join("；") }
        : { kind: "ok", text: `已上传 ${done} 个素材` },
    );
  }

  async function copyRef(asset: Asset) {
    const text = `![${asset.title.trim() || "素材"}](${assetRef(asset.id)})`;
    try {
      await navigator.clipboard.writeText(text);
      setCopied(asset.id);
      window.setTimeout(() => setCopied(""), 1500);
    } catch {
      setNotice({ kind: "error", text: "复制失败，请手动复制引用" });
    }
  }

  async function downloadAsset(asset: Asset) {
    try {
      const blob = await fetchBlob(`/assets/${asset.id}/download`);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = asset.filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 0);
    } catch {
      setNotice({ kind: "error", text: "下载失败，请稍后重试" });
    }
  }

  const totalPages = Math.max(1, Math.ceil((list.data?.total ?? 0) / (list.data?.page_size || 24)));
  const hasFilters = Boolean(kind || tag.trim() || q.trim());

  return (
    <section className="mx-auto max-w-5xl space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h1 className="text-xl font-semibold">素材库</h1>
        <div className="flex items-center gap-2">
          {canWrite && (
            <label className="btn-primary cursor-pointer focus-within:outline focus-within:outline-2 focus-within:outline-offset-2 focus-within:outline-brand-500">
              {uploading > 0 ? `上传中 ${uploading}…` : "上传素材"}
              <input
                className="sr-only"
                type="file"
                multiple
                accept="image/jpeg,image/png,image/webp,image/gif,video/mp4,audio/mpeg,application/pdf"
                onChange={(event) => void uploadFiles(event)}
                disabled={uploading > 0}
              />
            </label>
          )}
        </div>
      </div>

      {usage.data && (
        <p className="text-sm text-ink-500">
          共 {usage.data.count} 个素材 · 占用 {formatAssetSize(usage.data.total_size)}
          {Object.entries(usage.data.by_kind).map(([key, count]) => (
            <span key={key} className="ml-2">
              {ASSET_KIND_LABELS[key] ?? key} {count}
            </span>
          ))}
        </p>
      )}

      <div className="flex flex-wrap gap-2">
        <select className="input w-32" value={kind} onChange={(e) => { setKind(e.target.value); setPage(1); }}>
          <option value="">全部类型</option>
          {Object.entries(ASSET_KIND_LABELS).map(([value, label]) => (
            <option key={value} value={value}>{label}</option>
          ))}
        </select>
        <input className="input w-36" value={tag} onChange={(e) => { setTag(e.target.value); setPage(1); }} placeholder="标签" />
        <input className="input flex-1" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} placeholder="搜索标题或文件名" />
        <select className="input w-32" value={sort} onChange={(e) => { setSort(e.target.value); setPage(1); }}>
          <option value="created_desc">最新在前</option>
          <option value="created_asc">最早在前</option>
        </select>
      </div>

      {notice && (
        <p className={notice.kind === "ok" ? "text-sm text-brand-600" : "text-sm text-coral-600"}>
          {notice.text}
        </p>
      )}
      {list.isError && <InlineError>{errorText(list.error)}</InlineError>}
      {list.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
      {list.data?.items.length === 0 &&
        (hasFilters ? (
          <EmptyState title="没有匹配的素材" hint="调整筛选条件或清空搜索关键词" />
        ) : (
          <EmptyState
            title="还没有素材"
            hint={
              canWrite
                ? "上传图片、视频、音频或 PDF 后可在内容中引用"
                : "素材由编辑上传后在这里统一查看与引用"
            }
          />
        ))}

      <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
        {list.data?.items.map((asset) => {
          const thumb = asset.thumb_url ?? asset.preview_url;
          return (
            <div key={asset.id} className="card overflow-hidden p-0">
              <button
                type="button"
                className="block h-32 w-full bg-surface"
                onClick={() => openDetail(asset)}
              >
                {thumb ? (
                  <img className="h-full w-full object-cover" src={thumb} alt={asset.title} />
                ) : (
                  <span className="flex h-full items-center justify-center text-xs text-ink-500">
                    {ASSET_KIND_LABELS[asset.kind] ?? asset.kind}
                  </span>
                )}
              </button>
              <div className="space-y-1 p-3 text-sm">
                <p className="truncate font-medium" title={asset.title}>{asset.title}</p>
                <p className="text-xs text-ink-500">
                  {ASSET_KIND_LABELS[asset.kind] ?? asset.kind} · {formatAssetSize(asset.size)}
                </p>
                <div className="flex flex-wrap gap-1">
                  {asset.tags.map((item) => (
                    <span key={item} className="rounded-full bg-brand-50 px-2 py-0.5 text-xs text-brand-700">{item}</span>
                  ))}
                </div>
                {asset.kind === "image" && (
                  <button type="button" className="btn-secondary w-full text-xs" onClick={() => void copyRef(asset)}>
                    {copied === asset.id ? "已复制" : "复制引用"}
                  </button>
                )}
              </div>
            </div>
          );
        })}
      </div>

      {(list.data?.total ?? 0) > (list.data?.page_size || 24) && (
        <div className="flex items-center justify-center gap-3 text-sm">
          <button type="button" className="btn-secondary text-xs" disabled={page <= 1} onClick={() => setPage((n) => n - 1)}>上一页</button>
          <span className="text-ink-500">{page} / {totalPages}</span>
          <button type="button" className="btn-secondary text-xs" disabled={page >= totalPages} onClick={() => setPage((n) => n + 1)}>下一页</button>
        </div>
      )}

      {current && (
        <div className="space-y-3 card p-4">
          <div className="flex items-center justify-between">
            <h2 className="font-medium">素材详情</h2>
            <button type="button" className="btn-secondary text-xs" onClick={() => setSelectedAsset(null)}>关闭</button>
          </div>
          {current.preview_url && current.kind === "image" && (
            <img className="max-h-64 rounded-lg border border-line object-contain" src={current.preview_url} alt={current.title} />
          )}
          <p className="text-xs text-ink-500">
            {current.filename} · {current.mime} · {formatAssetSize(current.size)}
            {current.width && current.height ? ` · ${current.width}×${current.height}` : ""}
          </p>

          {canWrite && (
            <form
              className="space-y-2"
              onSubmit={(event) => {
                event.preventDefault();
                const title = editTitle.trim();
                if (!title) {
                  setNotice({ kind: "error", text: "标题不能为空" });
                  return;
                }
                update.mutate({
                  title,
                  tags: editTags.split(/[\s,，、；;]+/).filter(Boolean).slice(0, 20),
                });
              }}
            >
              <input className="input" maxLength={200} required value={editTitle} onChange={(e) => setEditTitle(e.target.value)} placeholder="标题" />
              <input className="input" value={editTags} onChange={(e) => setEditTags(e.target.value)} placeholder="标签，空格或标点分隔，最多 20 个" />
              <button className="btn-primary text-xs" disabled={update.isPending}>
                {update.isPending ? "保存中…" : "保存信息"}
              </button>
            </form>
          )}

          <div className="space-y-1 text-sm">
            <p className="font-medium">被引用位置</p>
            {refs.isPending && <p className="text-sm text-ink-500">正在检查引用…</p>}
            {refs.isError && <InlineError>引用检查失败，请稍后重试</InlineError>}
            {refs.isSuccess && usageCount === 0 && <p className="text-sm text-ink-500">暂无内容引用</p>}
            {refs.data?.contents.map((item) => (
              <p key={`${item.id}-${item.version}`} className="text-ink-700">
                {item.title}（第 {item.version} 版）
              </p>
            ))}
            {refs.data && (refs.data.brand_kit.logo || refs.data.brand_kit.qr) && (
              <p className="text-sm text-ink-500">
                品牌套件：{refs.data.brand_kit.logo ? "Logo " : ""}
                {refs.data.brand_kit.qr ? "二维码" : ""}
              </p>
            )}
          </div>

          <div className="flex flex-wrap gap-2">
            {current.kind === "image" && (
              <button type="button" className="btn-secondary text-xs" onClick={() => void copyRef(current)}>
                {copied === current.id ? "已复制" : "复制引用"}
              </button>
            )}
            <button type="button" className="btn-secondary text-xs" onClick={() => void downloadAsset(current)}>
              下载文件
            </button>
            {canWrite && confirmDelete !== current.id && (
              <button type="button" className="btn-secondary text-xs" onClick={() => setConfirmDelete(current.id)}>
                删除
              </button>
            )}
          </div>
          {canWrite && confirmDelete === current.id && (
            <div className="space-y-2">
              <p className="text-sm text-coral-600">
                {refs.isSuccess
                  ? `已有 ${usageCount} 篇内容引用，删除后不再可插入，已发布文章图片不受影响。`
                  : "引用数量尚未确认，删除后不再可插入，已发布文章图片不受影响。"}
              </p>
              <div className="flex gap-2">
                <button
                  type="button"
                  className="btn-primary text-xs"
                  disabled={remove.isPending || refs.isPending}
                  onClick={() => remove.mutate()}
                >
                  {remove.isPending ? "删除中…" : "确认删除"}
                </button>
                <button type="button" className="btn-secondary text-xs" onClick={() => setConfirmDelete("")}>取消</button>
              </div>
            </div>
          )}
        </div>
      )}
    </section>
  );
}
