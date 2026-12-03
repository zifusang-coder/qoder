import { marked } from "marked";

import {
  resolveTokens,
  type PartialThemeTokens,
  type WechatThemeTokens,
} from "./wechatThemes";

const ALLOWED_TAGS = new Set([
  "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre", "code",
  "strong", "em", "del", "a", "img", "hr", "br",
]);

const ALLOWED_ATTRS: Record<string, string[]> = {
  a: ["href", "title"],
  img: ["src", "alt", "title"],
};

// With the default tokens this must reproduce the former STYLES constants
// byte for byte (locked by wechat.test.ts); only the token-driven values are
// interpolated. `li` keeps its own fixed line-height (1.8) because the legacy
// style sheet used a tighter list rhythm than the paragraph lineHeight token.
function buildStyles(theme: WechatThemeTokens): Record<string, string> {
  return {
    h1: `margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:${theme.headingColor};`,
    h2: `margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:${theme.headingColor};`,
    h3: `margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:${theme.headingColor};`,
    p: `margin:0 0 16px;font-size:${theme.fontSize};line-height:${theme.lineHeight};color:${theme.color};`,
    ul: "margin:0 0 16px;padding-left:22px;",
    ol: "margin:0 0 16px;padding-left:22px;",
    li: `margin:0 0 8px;font-size:${theme.fontSize};line-height:1.8;color:${theme.color};`,
    blockquote: `margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:${theme.blockquoteBg};color:#475569;`,
    pre: `margin:0 0 16px;padding:14px 16px;background:${theme.codeBg};border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;`,
    code: `font-family:Menlo,Consolas,monospace;font-size:13px;background:${theme.codeBg};padding:2px 5px;border-radius:4px;color:#be185d;`,
    a: "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
    img: `display:block;max-width:100%;height:auto;margin:16px auto;border-radius:${theme.imageRadius};`,
    hr: "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
  };
}

// Elements whose whole block (tags + text) must never reach the output.
const DANGEROUS_BLOCKS = ["script", "style", "iframe", "object", "embed", "svg", "math"];

// Only double-quoted `name="value"` pairs are considered; anything else is dropped.
const ATTRIBUTE_PATTERN = /([a-zA-Z-]+)\s*=\s*"([^"]*)"/g;

// Allowlist of URL schemes plus protocol-relative/absolute/relative/fragment forms.
const SAFE_URL_PATTERN = /^(?:https?:|mailto:|\/|#)/i;
const CONTROL_CHARS = /[\u0000-\u001f\u007f]/g;

function isSafeUrl(value: string): boolean {
  return SAFE_URL_PATTERN.test(value.replace(CONTROL_CHARS, "").trim());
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
    if ((attr === "href" || attr === "src") && !isSafeUrl(value)) continue;
    seen.add(attr);
    attrs += ` ${attr}="${value}"`;
  }
  return attrs;
}

function stripDangerousBlocks(html: string): string {
  let output = html.replace(/<!--[\s\S]*?-->/g, "");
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

export function styleWechatHtml(html: string, theme?: PartialThemeTokens): string {
  const tokens = resolveTokens(theme);
  const styles = buildStyles(tokens);
  let output = html;
  for (const [tag, style] of Object.entries(styles)) {
    const pattern = new RegExp(`<${tag}(\\s[^>]*)?>`, "gi");
    output = output.replace(
      pattern,
      (_match, attrs: string | undefined) => `<${tag}${attrs ?? ""} style="${style}">`,
    );
  }
  const sectionStyle = `font-size:${tokens.fontSize};line-height:${tokens.lineHeight};color:${tokens.color};`
    + (tokens.sectionPadding ? `padding:${tokens.sectionPadding};` : "")
    + "word-break:break-word;";
  return `<section style="${sectionStyle}">${output}</section>`;
}

export function markdownToWechat(
  markdown: string,
  theme?: PartialThemeTokens,
): string {
  const raw = marked.parse(markdown ?? "", { gfm: true, breaks: false }) as string;
  return styleWechatHtml(sanitizeWechatHtml(raw), theme);
}