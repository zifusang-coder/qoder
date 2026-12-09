import DOMPurify from "dompurify";
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { absoluteAssetUrl, type BrandKit, type PreviewUrls } from "../assets";
import { api, fetchBlob } from "../client";
import { previewApiPath } from "../media";
import { clipboardWriteSupported, previewStyle, previewTitle } from "../preview";
import { platformLabel } from "../types";
import { markdownToWechat } from "../wechat";
import {
  BUILTIN_THEMES,
  resolveTokens,
  type PartialThemeTokens,
} from "../wechatThemes";

interface Props {
  platform: string;
  contentKind: string;
  title: string;
  excerpt: string;
  cover: string | null;
  projectId: string;
  accountName: string | null;
  body?: string;
}

interface CustomWechatTheme {
  id: string;
  name: string;
  tokens: Record<string, string>;
}

// Same element whitelist as the C1 wechat sanitizer, plus the styled root
// <section> that markdownToWechat wraps the article body in and the GFM table
// structure the sanitizer now preserves.
export const WECHAT_ALLOWED_TAGS = [
  "section", "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre",
  "code", "strong", "em", "del", "a", "img", "hr", "br",
  "table", "thead", "tbody", "tfoot", "tr", "th", "td",
];

// `class` survives only because markdownToWechat/sanitizeWechatHtml already
// reduced it to a language-* hint on code/pre. Never add style/on* here.
export const WECHAT_ALLOWED_ATTR = [
  "href", "src", "alt", "title", "style", "class",
];

function useCoverUrl(projectId: string, path: string | null): string {
  const [url, setUrl] = useState("");
  useEffect(() => {
    if (!path) {
      setUrl("");
      return;
    }
    let active = true;
    let objectUrl = "";
    fetchBlob(previewApiPath(projectId, path))
      .then((blob) => {
        if (!active) return;
        objectUrl = URL.createObjectURL(blob);
        setUrl(objectUrl);
      })
      .catch(() => {
        if (active) setUrl("");
      });
    return () => {
      active = false;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [projectId, path]);
  return url;
}

function noteBullets(excerpt: string): string[] {
  const text = excerpt.trim();
  if (!text) return ["暂无正文"];
  const lines = text
    .split(/\n+/)
    .flatMap((line) => line.match(/[^。！？!?；;]+[。！？!?；;]?/g) ?? [line])
    .map((line) => line.trim())
    .filter(Boolean)
    .map((line) => (line.length > 24 ? line.slice(0, 24) + "…" : line));
  return lines.slice(0, 4);
}

function noteTags(heading: string, label: string): string[] {
  const keywords = heading
    .split(/[\s，,、。！？!?·:：|/#]+/)
    .map((word) => word.trim())
    .filter((word) => word.length >= 2 && word.length <= 8)
    .slice(0, 2);
  return Array.from(new Set([...keywords, label]));
}

function copyViaExecCommand(html: string): boolean {
  const holder = document.createElement("div");
  holder.contentEditable = "true";
  holder.innerHTML = html;
  const selection = window.getSelection();
  const previousRanges: Range[] = [];
  if (selection) {
    for (let index = 0; index < selection.rangeCount; index += 1) {
      previousRanges.push(selection.getRangeAt(index));
    }
  }
  try {
    document.body.appendChild(holder);
    const range = document.createRange();
    range.selectNodeContents(holder);
    selection?.removeAllRanges();
    selection?.addRange(range);
    return document.execCommand("copy");
  } finally {
    holder.remove();
    if (selection && previousRanges.length > 0) {
      try {
        selection.removeAllRanges();
        for (const previousRange of previousRanges) {
          selection.addRange(previousRange);
        }
      } catch {
        // Best effort: restoring the old selection must never mask a copy result.
      }
    }
  }
}

export default function PlatformPreview({
  platform,
  contentKind,
  title,
  excerpt,
  cover,
  projectId,
  accountName,
  body,
}: Props) {
  const style = previewStyle(platform);
  const url = useCoverUrl(projectId, cover);
  const [showWechat, setShowWechat] = useState(false);
  const [copyState, setCopyState] = useState<
    "" | "copied" | "failed" | "unsupported"
  >("");
  const [showSource, setShowSource] = useState(false);
  const sourceRef = useRef<HTMLTextAreaElement>(null);
  const [themeKey, setThemeKey] = useState("builtin:default");
  const [customThemes, setCustomThemes] = useState<CustomWechatTheme[]>([]);

  useEffect(() => {
    if (platform !== "wechat") return;
    let active = true;
    // 401/403 等失败场景回落为空列表：仅影响主题选项，不打断预览。
    api<CustomWechatTheme[]>("/wechat-themes")
      .then((themes) => {
        if (active) setCustomThemes(themes ?? []);
      })
      .catch(() => {
        if (active) setCustomThemes([]);
      });
    return () => {
      active = false;
    };
  }, [platform]);

  const canWriteHtml = clipboardWriteSupported({
    isSecureContext: typeof window !== "undefined" && window.isSecureContext,
    clipboard: typeof navigator !== "undefined" ? navigator.clipboard : null,
    hasClipboardItem: typeof ClipboardItem !== "undefined",
  });
  const activeTokens = useMemo<PartialThemeTokens | undefined>(() => {
    if (themeKey.startsWith("custom:")) {
      const found = customThemes.find((t) => `custom:${t.id}` === themeKey);
      return found ? (found.tokens as PartialThemeTokens) : undefined;
    }
    return BUILTIN_THEMES.find((t) => `builtin:${t.key}` === themeKey)?.tokens;
  }, [themeKey, customThemes]);
  const resolvedTokens = useMemo(
    () => resolveTokens(activeTokens),
    [activeTokens],
  );
  // 二维码只在主题开启且已有正文时查询；任何一步失败都静默省略二维码，
  // 不阻塞正文预览（正文与复制仍走同一 safeHtml）。
  const qrWanted =
    platform === "wechat" && resolvedTokens.showQr === "on" && Boolean(body);
  const brandKit = useQuery({
    queryKey: ["brand-kit"],
    queryFn: () => api<BrandKit>("/brand-kit"),
    enabled: qrWanted,
    retry: false,
  });
  const qrAssetId = brandKit.data?.qr_asset_id ?? "";
  const qrPreview = useQuery({
    queryKey: ["asset-preview-url", qrAssetId],
    queryFn: async () => {
      const ref = `nm-asset:${qrAssetId}`;
      const resp = await api<PreviewUrls>("/assets/preview-urls", {
        method: "POST",
        body: JSON.stringify({ refs: [ref] }),
      });
      return absoluteAssetUrl(resp.urls[ref] ?? "", window.location.origin);
    },
    enabled: qrWanted && Boolean(qrAssetId),
    retry: false,
  });
  const qrUrl = qrPreview.data ?? "";
  const wechatHtml = useMemo(
    () =>
      platform === "wechat" && body
        ? markdownToWechat(body, activeTokens, { qrUrl })
        : "",
    [platform, body, activeTokens, qrUrl],
  );
  // R27: sanitize again immediately before each sink, even though C1 already did.
  const safeHtml = useMemo(
    () =>
      platform === "wechat" && wechatHtml
        ? DOMPurify.sanitize(wechatHtml, {
            ALLOWED_TAGS: WECHAT_ALLOWED_TAGS,
            ALLOWED_ATTR: WECHAT_ALLOWED_ATTR,
          })
        : "",
    [platform, wechatHtml],
  );
  const heading = previewTitle(title, platformLabel(platform));
  const account = accountName || "未关联账号";

  useEffect(() => {
    setCopyState("");
  }, [safeHtml]);

  useEffect(() => {
    if (showSource && sourceRef.current) {
      sourceRef.current.focus();
      sourceRef.current.select();
    }
  }, [showSource]);

  async function copyWechatHtml() {
    if (!safeHtml) return;
    const plain = safeHtml.replace(/<[^>]+>/g, "");
    if (canWriteHtml) {
      try {
        await navigator.clipboard.write([
          new ClipboardItem({
            "text/html": new Blob([safeHtml], { type: "text/html" }),
            "text/plain": new Blob([plain], { type: "text/plain" }),
          }),
        ]);
        setCopyState("copied");
        return;
      } catch {
        // 被拒绝时落到 execCommand 兜底
      }
    }
    let ok = false;
    try {
      ok = copyViaExecCommand(safeHtml);
    } catch {
      ok = false;
    }
    if (ok) setCopyState("copied");
    else setCopyState(canWriteHtml ? "failed" : "unsupported");
  }

  return (
    <div className="space-y-2">
      <div
        className={`overflow-hidden rounded-2xl border shadow-sm ${style.frame}`}
      >
        <div
          className={`flex items-center justify-between gap-2 px-4 py-2 text-xs ${style.header}`}
        >
          <span className="font-medium">{platformLabel(platform)}</span>
          <span className="truncate opacity-80">{account}</span>
        </div>
        {style.layout === "video" ? (
          <div className="relative mx-auto aspect-[9/16] w-full max-w-56 overflow-hidden bg-ink-900">
            {url ? (
              <img
                className="h-full w-full object-cover"
                src={url}
                alt={`${platformLabel(platform)} 封面`}
              />
            ) : (
              <div className="flex h-full items-center justify-center text-xs text-white/60">
                暂无封面
              </div>
            )}
            <div className="absolute inset-x-0 bottom-0 space-y-1 bg-gradient-to-t from-black/70 to-transparent p-3">
              <p className={`line-clamp-2 text-sm leading-snug ${style.title}`}>
                {heading}
              </p>
              <p className="line-clamp-2 text-xs text-white/70">
                {excerpt || "暂无正文"}
              </p>
            </div>
          </div>
        ) : style.layout === "note" ? (
          <div className="p-4">
            <div className="mx-auto flex aspect-[3/4] w-full max-w-60 flex-col gap-2 overflow-hidden rounded-xl border border-honey-100 bg-honey-50/40 p-3">
              <p className={`line-clamp-3 text-base leading-snug ${style.title}`}>
                {heading}
              </p>
              <ul className="min-h-0 flex-1 list-disc space-y-1 overflow-hidden pl-4 text-xs leading-snug text-ink-700">
                {noteBullets(excerpt).map((line, index) => (
                  <li key={`${index}-${line}`}>{line}</li>
                ))}
              </ul>
              <div className="flex flex-wrap gap-1">
                {noteTags(heading, platformLabel(platform)).map((tag) => (
                  <span
                    key={tag}
                    className={`rounded-full bg-white px-2 py-0.5 text-[10px] ${style.accent}`}
                  >
                    #{tag}
                  </span>
                ))}
              </div>
            </div>
          </div>
        ) : (
          <div className="space-y-2 p-4">
            <p className={`text-base leading-snug ${style.title}`}>{heading}</p>
            {url && (
              <img
                className="aspect-video w-full rounded-lg object-cover"
                src={url}
                alt={`${platformLabel(platform)} 封面`}
              />
            )}
            <p className="line-clamp-4 whitespace-pre-wrap text-sm leading-relaxed text-ink-700">
              {excerpt || "暂无正文"}
            </p>
            <p className={`text-xs ${style.accent}`}>
              {contentKind === "video" ? "视频内容" : "图文内容"}
            </p>
          </div>
        )}
      </div>
      {wechatHtml && (
        <div className="space-y-2">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn-secondary text-xs"
              aria-expanded={showWechat}
              onClick={() => setShowWechat((value) => !value)}
            >
              {showWechat ? "收起排版" : "公众号排版预览"}
            </button>
            <button
              type="button"
              className="btn-secondary text-xs disabled:cursor-not-allowed disabled:opacity-50"
              disabled={!safeHtml}
              onClick={() => void copyWechatHtml()}
            >
              复制到公众号
            </button>
            <button
              type="button"
              className="btn-secondary text-xs"
              aria-expanded={showSource}
              onClick={() => setShowSource((value) => !value)}
            >
              {showSource ? "隐藏 HTML 源码" : "显示 HTML 源码"}
            </button>
            <label className="flex items-center gap-1 text-xs text-ink-500">
              排版主题
              <select
                className="rounded-lg border border-line bg-white px-2 py-1 text-xs text-ink-700"
                aria-label="排版主题"
                value={themeKey}
                onChange={(event) => setThemeKey(event.target.value)}
              >
                {BUILTIN_THEMES.map((theme) => (
                  <option
                    key={`builtin:${theme.key}`}
                    value={`builtin:${theme.key}`}
                  >
                    {theme.name}
                  </option>
                ))}
                {customThemes.map((theme) => (
                  <option key={`custom:${theme.id}`} value={`custom:${theme.id}`}>
                    {theme.name}
                  </option>
                ))}
              </select>
            </label>
            {copyState === "copied" && (
              <span className="text-xs text-brand-600">已复制</span>
            )}
            {copyState === "failed" && (
              <span className="text-xs text-coral-600">
                复制失败，请展开排版预览或显示 HTML 源码后手动复制
              </span>
            )}
            {copyState === "unsupported" && (
              <span className="text-xs text-coral-600">
                当前环境不支持自动复制，请显示 HTML 源码后手动复制
              </span>
            )}
          </div>
          {showWechat && safeHtml && (
            <div
              className="max-h-80 overflow-y-auto rounded-xl border border-line bg-white p-4"
              dangerouslySetInnerHTML={{ __html: safeHtml }}
            />
          )}
          {showSource && safeHtml && (
            <div className="space-y-2">
              <textarea
                ref={sourceRef}
                readOnly
                className="h-48 w-full rounded-xl border border-line bg-paper p-3 font-mono text-[11px] text-ink-700"
                value={safeHtml}
                onFocus={(event) => event.currentTarget.select()}
              />
              <button
                type="button"
                className="btn-secondary text-xs"
                onClick={() => sourceRef.current?.select()}
              >
                全选文本
              </button>
            </div>
          )}
        </div>
      )}
      <p className="text-xs text-ink-500">
        预览按平台版式近似渲染，实际效果以平台客户端为准。
      </p>
    </div>
  );
}
