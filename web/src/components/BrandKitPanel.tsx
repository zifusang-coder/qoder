import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import type { Asset, BrandColor, BrandFont, BrandKit } from "../assets";
import { useAuth } from "../auth-context";
import { api } from "../client";
import { errorText } from "../types";
import AssetPicker from "./AssetPicker";

const MAX_COLORS = 8;
const FONT_ROLES: [string, string][] = [
  ["title", "标题字体"],
  ["body", "正文字体"],
];

export default function BrandKitPanel() {
  const qc = useQueryClient();
  const { isAdmin } = useAuth();
  const kit = useQuery({
    queryKey: ["brand-kit"],
    queryFn: () => api<BrandKit>("/brand-kit"),
  });
  const [draft, setDraft] = useState<BrandKit | null>(null);
  const [picking, setPicking] = useState<"" | "logo" | "qr">("");
  const [message, setMessage] = useState<{
    kind: "ok" | "error";
    text: string;
  } | null>(null);

  const current: BrandKit | null = draft ?? kit.data ?? null;

  function patch(next: Partial<BrandKit>) {
    if (!current) return;
    setDraft({ ...current, ...next });
    setMessage(null);
  }

  function setColor(index: number, next: Partial<BrandColor>) {
    if (!current) return;
    patch({
      colors: current.colors.map((color, i) =>
        i === index ? { ...color, ...next } : color,
      ),
    });
  }

  function setFont(role: string, field: "family" | "fallback", value: string) {
    if (!current) return;
    const next: BrandFont[] = FONT_ROLES.map(([key]) => {
      const existing =
        current.fonts.find((font) => font.role === key) ??
        { role: key, family: "", fallback: "" };
      return key === role ? { ...existing, [field]: value } : existing;
    });
    patch({ fonts: next });
  }

  const save = useMutation({
    mutationFn: () => {
      if (!current) throw new Error("品牌套件未加载");
      const colors = current.colors
        .map((color) => ({ name: color.name.trim(), hex: color.hex.trim() }))
        .filter((color) => color.name !== "" && color.hex !== "");
      const fonts = current.fonts
        .map((font) => ({
          role: font.role,
          family: font.family.trim(),
          fallback: (font.fallback ?? "").trim(),
        }))
        .filter((font) => font.family !== "");
      return api<BrandKit>("/brand-kit", {
        method: "PUT",
        body: JSON.stringify({
          logo_asset_id: current.logo_asset_id,
          qr_asset_id: current.qr_asset_id,
          colors,
          fonts,
        }),
      });
    },
    onSuccess: (data) => {
      setDraft(null);
      setMessage({ kind: "ok", text: "品牌套件已保存" });
      qc.setQueryData(["brand-kit"], data);
    },
    onError: (err) => setMessage({ kind: "error", text: errorText(err) }),
  });

  function pickAsset(asset: Asset) {
    if (picking === "logo") patch({ logo_asset_id: asset.id });
    if (picking === "qr") patch({ qr_asset_id: asset.id });
    setPicking("");
  }

  const fontFor = (role: string) =>
    current?.fonts.find((font) => font.role === role) ?? {
      role,
      family: "",
      fallback: "",
    };

  return (
    <section className="space-y-3 card p-6">
      <div className="flex items-center justify-between">
        <h2 className="font-medium">品牌套件</h2>
        {!isAdmin && <span className="text-xs text-ink-500">仅管理员可修改</span>}
      </div>
      {kit.isLoading && <p className="text-sm text-ink-500">加载中…</p>}
      {kit.isError && <p className="text-sm text-coral-600">品牌套件加载失败</p>}
      {current && (
        <>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="space-y-1">
              <span className="block text-sm text-ink-500">Logo 素材 ID</span>
              <div className="flex gap-2">
                <input className="input font-mono text-xs" readOnly value={current.logo_asset_id ?? ""} placeholder="未设置" />
                {isAdmin && (
                  <button type="button" className="btn-secondary text-xs" onClick={() => setPicking("logo")}>
                    选择
                  </button>
                )}
                {isAdmin && current.logo_asset_id && (
                  <button type="button" className="btn-secondary text-xs" onClick={() => patch({ logo_asset_id: null })}>
                    清除
                  </button>
                )}
              </div>
            </div>
            <div className="space-y-1">
              <span className="block text-sm text-ink-500">二维码素材 ID</span>
              <div className="flex gap-2">
                <input className="input font-mono text-xs" readOnly value={current.qr_asset_id ?? ""} placeholder="未设置" />
                {isAdmin && (
                  <button type="button" className="btn-secondary text-xs" onClick={() => setPicking("qr")}>
                    选择
                  </button>
                )}
                {isAdmin && current.qr_asset_id && (
                  <button type="button" className="btn-secondary text-xs" onClick={() => patch({ qr_asset_id: null })}>
                    清除
                  </button>
                )}
              </div>
            </div>
          </div>

          <div className="space-y-2">
            <div className="flex items-center justify-between">
              <span className="text-sm text-ink-500">色板（最多 {MAX_COLORS} 色）</span>
              {isAdmin && (
                <button
                  type="button"
                  className="btn-secondary text-xs"
                  disabled={current.colors.length >= MAX_COLORS}
                  onClick={() =>
                    patch({ colors: [...current.colors, { name: "", hex: "#2563EB" }] })
                  }
                >
                  添加颜色
                </button>
              )}
            </div>
            {current.colors.length === 0 && (
              <p className="text-sm text-ink-500">暂无色板</p>
            )}
            {current.colors.map((color, index) => (
              <div key={index} className="flex gap-2">
                <input className="input w-32" maxLength={20} readOnly={!isAdmin} value={color.name} onChange={(e) => setColor(index, { name: e.target.value })} placeholder="名称" />
                <input className="input w-32 font-mono" maxLength={7} readOnly={!isAdmin} value={color.hex} onChange={(e) => setColor(index, { hex: e.target.value })} placeholder="#RRGGBB" />
                {isAdmin && (
                  <button
                    type="button"
                    className="btn-secondary text-xs"
                    onClick={() => patch({ colors: current.colors.filter((_, i) => i !== index) })}
                  >
                    移除
                  </button>
                )}
              </div>
            ))}
          </div>

          <div className="space-y-2">
            {FONT_ROLES.map(([role, label]) => {
              const font = fontFor(role);
              return (
                <div key={role} className="grid gap-2 sm:grid-cols-2">
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>{label}</span>
                    <input className="input" maxLength={100} readOnly={!isAdmin} value={font.family} onChange={(e) => setFont(role, "family", e.target.value)} placeholder="例如 Source Han Sans" />
                  </label>
                  <label className="space-y-1 text-sm text-ink-500">
                    <span>回退字体（可选）</span>
                    <input className="input" maxLength={100} readOnly={!isAdmin} value={font.fallback ?? ""} onChange={(e) => setFont(role, "fallback", e.target.value)} placeholder="例如 sans-serif" />
                  </label>
                </div>
              );
            })}
          </div>

          {message && (
            <p className={message.kind === "ok" ? "text-sm text-brand-600" : "text-sm text-coral-600"}>
              {message.text}
            </p>
          )}
          {isAdmin && (
            <button type="button" className="btn-primary text-xs" disabled={save.isPending} onClick={() => save.mutate()}>
              {save.isPending ? "保存中…" : "保存品牌套件"}
            </button>
          )}
        </>
      )}
      {picking && (
        <AssetPicker
          title={picking === "logo" ? "选择 Logo" : "选择二维码"}
          onPick={pickAsset}
          onClose={() => setPicking("")}
        />
      )}
    </section>
  );
}
