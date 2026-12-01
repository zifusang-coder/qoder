import { marked } from "marked";

const ALLOWED_TAGS = new Set([
  "h1", "h2", "h3", "p", "ul", "ol", "li", "blockquote", "pre", "code",
  "strong", "em", "del", "a", "img", "hr", "br",
]);

const ALLOWED_ATTRS: Record<string, string[]> = {
  a: ["href", "title"],
  img: ["src", "alt", "title"],
};

const STYLES: Record<string, string> = {
  h1: "margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:#111827;",
  h2: "margin:28px 0 14px;font-size:21px;font-weight:700;line-height:1.4;color:#111827;",
  h3: "margin:24px 0 12px;font-size:18px;font-weight:600;line-height:1.5;color:#111827;",
  p: "margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;",
  ul: "margin:0 0 16px;padding-left:22px;",
  ol: "margin:0 0 16px;padding-left:22px;",
  li: "margin:0 0 8px;font-size:15px;line-height:1.8;color:#374151;",
  blockquote: "margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:#f8fafc;color:#475569;",
  pre: "margin:0 0 16px;padding:14px 16px;background:#f3f4f6;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;",
  code: "font-family:Menlo,Consolas,monospace;font-size:13px;background:#f3f4f6;padding:2px 5px;border-radius:4px;color:#be185d;",
  a: "color:#2563eb;text-decoration:none;border-bottom:1px solid #bfdbfe;",
  img: "display:block;max-width:100%;height:auto;margin:16px auto;border-radius:8px;",
  hr: "border:none;border-top:1px solid #e5e7eb;margin:24px 0;",
};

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

export function styleWechatHtml(html: string): string {
  let output = html;
  for (const [tag, style] of Object.entries(STYLES)) {
    const pattern = new RegExp(`<${tag}(\\s[^>]*)?>`, "gi");
    output = output.replace(
      pattern,
      (_match, attrs: string | undefined) => `<${tag}${attrs ?? ""} style="${style}">`,
    );
  }
  return `<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;">${output}</section>`;
}

export function markdownToWechat(markdown: string): string {
  const raw = marked.parse(markdown ?? "", { gfm: true, breaks: false }) as string;
  return styleWechatHtml(sanitizeWechatHtml(raw));
}