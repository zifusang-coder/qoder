import { marked } from "marked";

import {
  resolveTokens,
  type PartialThemeTokens,
  type WechatThemeTokens,
} from "./wechatThemes";

const ALLOWED_TAGS = new Set([
  "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre", "code",
  "strong", "em", "del", "a", "img", "hr", "br",
  // GFM tables: keep the structure instead of degrading to loose text.
  "table", "thead", "tbody", "tfoot", "tr", "th", "td",
]);

// `class` is only ever accepted on code/pre and only as a `language-*` hint,
// mirroring backend/app/services/wechat_render.py (`_LANGUAGE_CLASS`).
const ALLOWED_ATTRS: Record<string, string[]> = {
  a: ["href", "title"],
  img: ["src", "alt", "title"],
  code: ["class"],
  pre: ["class"],
};

const LANGUAGE_CLASS = /^language-[A-Za-z0-9_+-]+$/;

// With the default tokens this must reproduce the former STYLES constants
// byte for byte except for `li` (locked by wechatThemeTokens.test.ts). `li`
// intentionally follows the theme `lineHeight` so the in-app preview matches
// what the backend renders after freepublish (预览即所得); the legacy sheet
// used a tighter 1.8 list rhythm that the backend never had.
function buildStyles(theme: WechatThemeTokens): Record<string, string> {
  const indent =
    theme.firstLineIndent !== "" && theme.firstLineIndent !== "0"
      ? `text-indent:${theme.firstLineIndent};`
      : "";
  const blockquote =
    theme.blockquoteStyle === "bar"
      ? `margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:${theme.blockquoteBg};color:#475569;`
      : `margin:0 0 16px;padding:14px 16px;border-radius:8px;background:${theme.blockquoteBg};color:#475569;`;
  const divider = {
    line: "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
    dashed: "border:none;border-top:1px dashed #cbd5e1;margin:24px 0;",
    none: "border:none;margin:24px 0;",
  }[theme.dividerStyle];
  const shadow =
    theme.imageShadow === "soft"
      ? "box-shadow:0 4px 14px rgba(15,23,42,0.12);"
      : "";
  return {
    h1: `margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:${theme.headingColor};`,
    h2: `margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:${theme.headingColor};`,
    h3: `margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:${theme.headingColor};`,
    p: `margin:0 0 ${theme.paragraphSpacing};font-size:${theme.fontSize};line-height:${theme.lineHeight};color:${theme.color};${indent}`,
    ul: "margin:0 0 16px;padding-left:22px;",
    ol: "margin:0 0 16px;padding-left:22px;",
    li: `margin:0 0 8px;font-size:${theme.fontSize};line-height:${theme.lineHeight};color:${theme.color};`,
    blockquote,
    pre: `margin:0 0 16px;padding:14px 16px;background:${theme.codeBg};border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;`,
    code: `font-family:Menlo,Consolas,monospace;font-size:13px;background:${theme.codeBg};padding:2px 5px;border-radius:4px;color:#be185d;`,
    a: "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
    img: `display:block;max-width:100%;height:auto;margin:16px auto;border-radius:${theme.imageRadius};${shadow}`,
    hr: divider,
  };
}

// Elements whose whole block (tags + text) must never reach the output.
const DANGEROUS_BLOCKS = ["script", "style", "iframe", "object", "embed", "svg", "math"];

// Only double-quoted `name="value"` pairs are considered; anything else is dropped.
const ATTRIBUTE_PATTERN = /([a-zA-Z-]+)\s*=\s*"([^"]*)"/g;

// Allowlist of URL schemes plus absolute/relative/fragment forms.
const SAFE_URL_PATTERN = /^(?:https?:|mailto:|\/|#)/i;
const NM_ASSET_PATTERN = /^nm-asset:/i;
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/;

// Mirrors the backend sanitizer: reject protocol-relative urls and urls with
// control characters; nm-asset references are only valid on <img src>.
function isSafeUrl(value: string, allowNmAsset = false): boolean {
  const trimmed = value.trim();
  if (CONTROL_CHARS.test(trimmed)) return false;
  if (trimmed.startsWith("//")) return false;
  if (NM_ASSET_PATTERN.test(trimmed)) return allowNmAsset;
  return SAFE_URL_PATTERN.test(trimmed);
}

function sanitizeAttributes(tagName: string, rawAttrs: string): string {
  const allowed = new Set(ALLOWED_ATTRS[tagName] ?? []);
  if (allowed.size === 0) return "";
  const seen = new Set<string>();
  let attrs = "";
  for (const match of rawAttrs.matchAll(ATTRIBUTE_PATTERN)) {
    const attr = match[1].toLowerCase();
    const value = match[2];
    if (!allowed.has(attr) || seen.has(attr)) continue;
    if (attr === "href" || attr === "src") {
      if (!isSafeUrl(value, tagName === "img" && attr === "src")) continue;
    }
    if (attr === "class" && !LANGUAGE_CLASS.test(value)) continue;
    seen.add(attr);
    attrs += ` ${attr}="${value}"`;
  }
  return attrs;
}

function stripDangerousBlocks(html: string): string {
  let output = html.replace(/\u0000/g, "").replace(/<!--[\s\S]*?-->/g, "");
  for (const name of DANGEROUS_BLOCKS) {
    output = output.replace(
      new RegExp(`<${name}(?:\\s[^>]*)?>[\\s\\S]*?<\\/${name}\\s*>`, "gi"),
      "",
    );
  }
  return output;
}

export function sanitizeWechatHtml(html: string): string {
  return stripDangerousBlocks(html).replace(/<[^>]*>/g, (tag) => {
    const match = /^<\s*(\/?)\s*([a-zA-Z0-9]+)([^>]*)>$/.exec(tag);
    if (!match) return "";
    const [, closing, rawName, rawAttrs] = match;
    const name = rawName.toLowerCase();
    if (!ALLOWED_TAGS.has(name)) return "";
    if (closing) return `</${name}>`;
    return `<${name}${sanitizeAttributes(name, rawAttrs)}>`;
  });
}

function styleBody(html: string, tokens: WechatThemeTokens): string {
  const styles = buildStyles(tokens);
  let output = html;
  for (const [tag, style] of Object.entries(styles)) {
    const pattern = new RegExp(`<${tag}(\\s[^>]*)?>`, "gi");
    output = output.replace(
      pattern,
      (_match, attrs: string | undefined) => `<${tag}${attrs ?? ""} style="${style}">`,
    );
  }
  if (tokens.captionFontSize && tokens.captionColor) {
    const caption = `font-size:${tokens.captionFontSize};color:${tokens.captionColor};`;
    output = output.replace(
      /<em(\s[^>]*)?>/gi,
      (_match, attrs: string | undefined) => `<em${attrs ?? ""} style="${caption}">`,
    );
  }
  return output;
}

function wrapSection(body: string, tokens: WechatThemeTokens): string {
  const sectionStyle = `font-size:${tokens.fontSize};line-height:${tokens.lineHeight};color:${tokens.color};`
    + (tokens.sectionPadding ? `padding:${tokens.sectionPadding};` : "")
    + "word-break:break-word;";
  return `<section style="${sectionStyle}">${body}</section>`;
}

// Python html.escape(quote=True) parity, including the &#x27; apostrophe form.
const HTML_ESCAPES: Record<string, string> = {
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#x27;",
};

export function escapeWechatHtml(value: string): string {
  return value.replace(/[&<>"']/g, (char) => HTML_ESCAPES[char]);
}

function followGuideBlock(tokens: WechatThemeTokens): string {
  if (tokens.followGuide !== "on") return "";
  const label = (tokens.followGuideText ?? "").trim();
  const text = label
    ? `点击上方蓝字关注「${escapeWechatHtml(label)}」`
    : "点击上方蓝字关注我们";
  return (
    '<section style="margin:0 0 20px;padding:12px 16px;border-radius:8px;'
    + "background:#eff6ff;text-align:center;font-size:13px;line-height:1.6;"
    + `color:#1d4ed8;">${text}</section>`
  );
}

function tailComponents(tokens: WechatThemeTokens, qrUrl: string): string {
  const blocks: string[] = [];
  const qr = (qrUrl ?? "").trim();
  if (tokens.showQr === "on" && /^https?:\/\//i.test(qr)) {
    blocks.push(
      '<p style="margin:0 0 8px;font-size:14px;color:#374151;">扫码关注</p>'
      + `<img src="${escapeWechatHtml(qr)}" alt="扫码关注" `
      + 'style="display:block;width:160px;height:160px;margin:0 auto;'
      + 'border-radius:8px;">',
    );
  }
  if (tokens.showRelatedPosts === "on") {
    const title = (tokens.relatedPostsTitle ?? "").trim();
    const label = title ? escapeWechatHtml(title) : "往期推荐";
    blocks.push(
      '<p style="margin:16px 0 8px;font-size:15px;font-weight:700;'
      + `color:#111827;">${label}</p>`
      + '<p style="margin:0;font-size:13px;color:#94a3b8;">'
      + "发布后可在公众号后台插入往期文章链接</p>",
    );
  }
  if (blocks.length === 0) return "";
  return (
    '<section style="margin:24px 0 0;padding:16px 0 0;'
    + 'border-top:1px solid #e5e7eb;text-align:center;">'
    + blocks.join("")
    + "</section>"
  );
}

export function styleWechatHtml(html: string, theme?: PartialThemeTokens): string {
  const tokens = resolveTokens(theme);
  return wrapSection(styleBody(html, tokens), tokens);
}

export interface WechatRenderOptions {
  qrUrl?: string;
}

export function markdownToWechat(
  markdown: string,
  theme?: PartialThemeTokens,
  options?: WechatRenderOptions,
): string {
  const tokens = resolveTokens(theme);
  const raw = marked.parse(markdown ?? "", { gfm: true, breaks: false }) as string;
  const body = styleBody(sanitizeWechatHtml(raw), tokens);
  const content = followGuideBlock(tokens)
    + body
    + tailComponents(tokens, options?.qrUrl ?? "");
  return wrapSection(content, tokens);
}
