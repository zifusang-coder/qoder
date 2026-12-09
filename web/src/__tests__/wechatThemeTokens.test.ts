import { describe, expect, it } from "vitest";

import { sanitizeWechatHtml, markdownToWechat } from "../wechat";
import {
  WECHAT_ALLOWED_ATTR,
  WECHAT_ALLOWED_TAGS,
} from "../components/PlatformPreview";
import { BUILTIN_THEMES, DEFAULTS, resolveTokens } from "../wechatThemes";

const TOKEN_KEYS = [
  "blockquoteBg",
  "blockquoteStyle",
  "captionColor",
  "captionFontSize",
  "codeBg",
  "color",
  "dividerStyle",
  "firstLineIndent",
  "followGuide",
  "followGuideText",
  "fontSize",
  "headingColor",
  "imageRadius",
  "imageShadow",
  "lineHeight",
  "paragraphSpacing",
  "relatedPostsTitle",
  "sectionPadding",
  "showQr",
  "showRelatedPosts",
];

// Byte-for-byte output captured from the pre-extension implementation. This
// baseline covers the pure-body markdown only (no tables / fenced code); the
// structural elements added later are byte-locked separately below, matching
// the backend T7 whitelist in backend/app/services/wechat_render.py.
// `li` now follows the theme lineHeight (1.85 by default) so the preview is
// exactly what the backend renders after freepublish ("预览即所得"); plain
// body paragraphs were already on the same token, so their bytes never moved.
const BASELINE_MARKDOWN =
  "# 标题\n\n正文 **粗**\n\n- 一\n- 二\n\n> 引用\n\n---\n\n`code`\n\n![图](https://example.com/a.png)";

const BASELINE_HTML =
  '<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;"><h1 style="margin:32px 0 16px;font-size:24px;font-weight:700;line-height:1.4;color:#111827;">标题</h1>\n<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;">正文 <strong>粗</strong></p>\n<ul style="margin:0 0 16px;padding-left:22px;">\n<li style="margin:0 0 8px;font-size:15px;line-height:1.85;color:#374151;">一</li>\n<li style="margin:0 0 8px;font-size:15px;line-height:1.85;color:#374151;">二</li>\n</ul>\n<blockquote style="margin:0 0 16px;padding:12px 16px;border-left:3px solid #93c5fd;background:#f8fafc;color:#475569;">\n<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;">引用</p>\n</blockquote>\n<hr style="border:none;border-top:1px solid #e5e7eb;margin:24px 0;">\n<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;"><code style="font-family:Menlo,Consolas,monospace;font-size:13px;background:#f3f4f6;padding:2px 5px;border-radius:4px;color:#be185d;">code</code></p>\n<p style="margin:0 0 16px;font-size:15px;line-height:1.85;color:#374151;"><img src="https://example.com/a.png" alt="图" style="display:block;max-width:100%;height:auto;margin:16px auto;border-radius:8px;"></p>\n</section>';

// Structural, non-body elements are locked to the new sanitizer bytes, in line
// with backend T7. Tables stay unstyled (no entries in buildStyles), so the
// only change versus pre-fix is that the structure survives instead of being
// flattened to text.
const TABLE_HTML =
  '<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;"><table>\n<thead>\n<tr>\n<th>列一</th>\n<th>列二</th>\n</tr>\n</thead>\n<tbody><tr>\n<td>甲</td>\n<td>乙</td>\n</tr>\n</tbody></table>\n</section>';

const FENCE_HTML =
  '<section style="font-size:15px;line-height:1.85;color:#374151;word-break:break-word;"><pre style="margin:0 0 16px;padding:14px 16px;background:#f3f4f6;border-radius:8px;overflow-x:auto;font-size:13px;line-height:1.6;"><code class="language-python" style="font-family:Menlo,Consolas,monospace;font-size:13px;background:#f3f4f6;padding:2px 5px;border-radius:4px;color:#be185d;">print(1)\n</code></pre>\n</section>';

describe("theme token extensions", () => {
  it("exposes all twenty token keys with documented defaults", () => {
    expect(Object.keys(DEFAULTS).sort()).toEqual(TOKEN_KEYS);
    expect(DEFAULTS.paragraphSpacing).toBe("16px");
    expect(DEFAULTS.firstLineIndent).toBe("0");
    expect(DEFAULTS.blockquoteStyle).toBe("bar");
    expect(DEFAULTS.dividerStyle).toBe("line");
    expect(DEFAULTS.imageShadow).toBe("none");
    expect(DEFAULTS.captionFontSize).toBe("");
    expect(DEFAULTS.captionColor).toBe("");
    expect(DEFAULTS.followGuide).toBe("off");
    expect(DEFAULTS.followGuideText).toBe("");
    expect(DEFAULTS.showQr).toBe("off");
    expect(DEFAULTS.showRelatedPosts).toBe("off");
    expect(DEFAULTS.relatedPostsTitle).toBe("往期推荐");
  });

  it("resolveTokens fills every key for builtin and custom themes", () => {
    for (const theme of BUILTIN_THEMES) {
      const tokens = resolveTokens(theme.tokens);
      expect(Object.keys(tokens).sort()).toEqual(TOKEN_KEYS);
    }
    const custom = resolveTokens({ paragraphSpacing: "24px", dividerStyle: "dashed" });
    expect(Object.keys(custom).sort()).toEqual(TOKEN_KEYS);
    expect(custom.paragraphSpacing).toBe("24px");
    expect(custom.dividerStyle).toBe("dashed");
    expect(custom.followGuide).toBe("off");
  });

  it("keeps defaults off and output byte-identical", () => {
    expect(DEFAULTS.followGuide).toBe("off");
    expect(DEFAULTS.showQr).toBe("off");
    expect(DEFAULTS.showRelatedPosts).toBe("off");
    const html = markdownToWechat(BASELINE_MARKDOWN);
    expect(html).toBe(BASELINE_HTML);
    expect(html).not.toContain("text-indent");
    expect(html).not.toContain("box-shadow");
    expect(html).not.toContain("点击上方蓝字");
    expect(html).not.toContain("扫码关注");
    // Root <section> only: neither the follow guide nor the tail block exists.
    expect(html.match(/<section/g)).toHaveLength(1);
  });

  it("drives list item line-height from the theme token (预览即所得)", () => {
    // Pinned by T8 carry-over: the backend renders `li` with the theme
    // lineHeight, so the preview must not keep its own tighter 1.8 rhythm.
    expect(markdownToWechat("- 一")).toContain(
      '<li style="margin:0 0 8px;font-size:15px;line-height:1.85;color:#374151;">',
    );
    expect(markdownToWechat("- 一", { lineHeight: "2" })).toContain(
      '<li style="margin:0 0 8px;font-size:15px;line-height:2;color:#374151;">',
    );
    const minimal = BUILTIN_THEMES.find((theme) => theme.key === "minimal");
    expect(markdownToWechat("- 一", minimal?.tokens)).toContain(
      "line-height:2;color:#374151;",
    );
  });

  it("injects paragraph spacing and first line indent", () => {
    const html = markdownToWechat("正文", {
      paragraphSpacing: "24px",
      firstLineIndent: "2em",
    });
    expect(html).toContain(
      '<p style="margin:0 0 24px;font-size:15px;line-height:1.85;color:#374151;text-indent:2em;">',
    );
    // "0" means no indent, matching the backend.
    expect(markdownToWechat("正文", { firstLineIndent: "0" })).not.toContain(
      "text-indent",
    );
  });

  it("branches blockquote styles", () => {
    const bar = markdownToWechat("> 引用");
    expect(bar).toContain("border-left:3px solid #93c5fd;");
    const card = markdownToWechat("> 引用", { blockquoteStyle: "card" });
    expect(card).toContain(
      '<blockquote style="margin:0 0 16px;padding:14px 16px;border-radius:8px;background:#f8fafc;color:#475569;">',
    );
    expect(card).not.toContain("border-left");
  });

  it("branches divider styles", () => {
    const dashed = markdownToWechat("---", { dividerStyle: "dashed" });
    expect(dashed).toContain(
      '<hr style="border:none;border-top:1px dashed #cbd5e1;margin:24px 0;">',
    );
    const none = markdownToWechat("---", { dividerStyle: "none" });
    expect(none).toContain('<hr style="border:none;margin:24px 0;">');
    expect(none).not.toContain("border-top");
  });

  it("adds a soft image shadow only when requested", () => {
    const md = "![图](https://example.com/a.png)";
    expect(markdownToWechat(md)).not.toContain("box-shadow");
    expect(markdownToWechat(md, { imageShadow: "soft" })).toContain(
      "box-shadow:0 4px 14px rgba(15,23,42,0.12);",
    );
  });

  it("applies caption styling to every em", () => {
    const html = markdownToWechat("a *x* and *y*", {
      captionFontSize: "12px",
      captionColor: "#94a3b8",
    });
    expect(
      html.match(/<em style="font-size:12px;color:#94a3b8;">/g),
    ).toHaveLength(2);
    // Both tokens are required; a lone caption token changes nothing.
    expect(
      markdownToWechat("a *x*", { captionFontSize: "12px" }),
    ).not.toContain('<em style="');
    expect(
      markdownToWechat("a *x*", { captionColor: "#94a3b8" }),
    ).not.toContain('<em style="');
  });
});

describe("gfm tables and code language classes", () => {
  it("keeps the table structure byte for byte under default tokens", () => {
    const html = markdownToWechat("| 列一 | 列二 |\n| --- | --- |\n| 甲 | 乙 |");
    expect(html).toBe(TABLE_HTML);
    expect(html).toContain("<table>");
    expect(html).toContain("<tr>");
    expect(html).toContain("<td>甲</td>");
    expect(html).not.toContain("&lt;table&gt;");
  });

  it("keeps the language class on fenced code", () => {
    const html = markdownToWechat("```python\nprint(1)\n```");
    expect(html).toBe(FENCE_HTML);
    expect(html).toContain('class="language-python"');
  });

  it("drops classes that are not language-* hints", () => {
    const html = markdownToWechat('<pre class="evil">x</pre>');
    expect(html).not.toContain('class="evil"');
    expect(html).not.toContain("evil");
    expect(html).toContain("<pre style=");
    // Only the strict language-* form survives, on code/pre only.
    expect(
      sanitizeWechatHtml('<code class="language-python">x</code>'),
    ).toBe('<code class="language-python">x</code>');
    expect(
      sanitizeWechatHtml('<code class="evil language-python">x</code>'),
    ).toBe("<code>x</code>");
    expect(
      sanitizeWechatHtml('<span class="language-python">x</span>'),
    ).toBe("x");
  });
});

describe("wechat guide components", () => {
  it("renders the follow guide before the body with escaped text", () => {
    const html = markdownToWechat(
      "正文",
      { followGuide: "on", followGuideText: "<b>号</b>" },
    );
    expect(html).toContain(
      '<section style="margin:0 0 20px;padding:12px 16px;border-radius:8px;background:#eff6ff;text-align:center;font-size:13px;line-height:1.6;color:#1d4ed8;">点击上方蓝字关注「&lt;b&gt;号&lt;/b&gt;」</section>',
    );
    expect(html).toContain("&lt;b&gt;号&lt;/b&gt;");
    expect(html.indexOf("点击上方蓝字")).toBeLessThan(html.indexOf("正文"));
  });

  it("escapes apostrophes in guide text like Python html.escape", () => {
    const html = markdownToWechat("正文", {
      followGuide: "on",
      followGuideText: "O'Reilly",
    });
    expect(html).toContain("O&#x27;Reilly");
    expect(html).not.toContain("O'Reilly");
  });

  it("falls back to the generic follow copy when text is empty", () => {
    const html = markdownToWechat("正文", {
      followGuide: "on",
      followGuideText: "   ",
    });
    expect(html).toContain("点击上方蓝字关注我们");
    expect(html).not.toContain("「");
  });

  it("renders the QR block only for http(s) urls", () => {
    const on = { showQr: "on" as const };
    const html = markdownToWechat("正文", on, {
      qrUrl: "https://mmbiz.qpic.cn/qr.png",
    });
    expect(html).toContain(
      '<img src="https://mmbiz.qpic.cn/qr.png" alt="扫码关注" style="display:block;width:160px;height:160px;margin:0 auto;border-radius:8px;">',
    );
    expect(html).toContain("扫码关注");

    expect(
      markdownToWechat("正文", on, { qrUrl: "javascript:alert(1)" }),
    ).not.toContain("扫码关注");
    expect(
      markdownToWechat("正文", on, { qrUrl: "//evil.example/qr.png" }),
    ).not.toContain("扫码关注");
    expect(
      markdownToWechat("正文", on, { qrUrl: "ftp://example.com/qr.png" }),
    ).not.toContain("扫码关注");
    // showQr on without a usable url omits the whole block.
    expect(markdownToWechat("正文", on)).not.toContain(
      'margin:24px 0 0;padding:16px 0 0;',
    );
  });

  it("escapes QR urls as attribute values", () => {
    const html = markdownToWechat("正文", { showQr: "on" }, {
      qrUrl: 'https://example.com/qr.png?a=1&b="2"',
    });
    expect(html).toContain(
      'src="https://example.com/qr.png?a=1&amp;b=&quot;2&quot;"',
    );
  });

  it("renders related posts after the QR block with a fallback title", () => {
    const html = markdownToWechat(
      "正文",
      { followGuide: "on", showQr: "on", showRelatedPosts: "on" },
      { qrUrl: "https://mmbiz.qpic.cn/qr.png" },
    );
    expect(html).toContain(
      '<section style="margin:24px 0 0;padding:16px 0 0;border-top:1px solid #e5e7eb;text-align:center;">',
    );
    // root + follow guide + tail section
    expect(html.match(/<section/g)).toHaveLength(3);
    expect(html.indexOf("扫码关注")).toBeLessThan(html.indexOf("往期推荐"));
    expect(html.indexOf("正文")).toBeLessThan(html.indexOf("扫码关注"));
    expect(html).toContain(
      '<p style="margin:16px 0 8px;font-size:15px;font-weight:700;color:#111827;">往期推荐</p>',
    );
  });

  it("uses and escapes a custom related posts title", () => {
    const html = markdownToWechat("正文", {
      showRelatedPosts: "on",
      relatedPostsTitle: "A&B",
    });
    expect(html).toContain(
      '<p style="margin:16px 0 8px;font-size:15px;font-weight:700;color:#111827;">A&amp;B</p>',
    );
    expect(html).toContain("发布后可在公众号后台插入往期文章链接");
  });
});

describe("sanitizer parity with backend", () => {
  it("keeps nm-asset only on img src", () => {
    expect(
      sanitizeWechatHtml('<img src="nm-asset:asset-1" alt="素材">'),
    ).toContain('src="nm-asset:asset-1"');
    expect(
      sanitizeWechatHtml('<a href="nm-asset:asset-1">素材</a>'),
    ).not.toContain("nm-asset:");
  });

  it("drops urls containing control characters", () => {
    expect(
      sanitizeWechatHtml('<img src="https://exa\u0001mple.com/a.png">'),
    ).not.toContain("src=");
    expect(sanitizeWechatHtml("<p>\u0000正文</p>")).not.toContain("\u0000");
  });

  it("rejects protocol-relative urls", () => {
    expect(
      sanitizeWechatHtml('<img src="//evil.example/a.png">'),
    ).not.toContain("evil.example");
  });

  it("keeps case-insensitive http(s) urls", () => {
    expect(
      sanitizeWechatHtml('<a href="HTTPS://example.com">ok</a>'),
    ).toContain('href="HTTPS://example.com"');
  });

  it("keeps tables and language classes through the preview sink whitelist", () => {
    for (const tag of ["table", "thead", "tbody", "tfoot", "tr", "th", "td"]) {
      expect(WECHAT_ALLOWED_TAGS).toContain(tag);
    }
    // `class` must survive DOMPurify, but only because the first sanitizer
    // already collapsed it to language-*; event handler attrs stay banned.
    expect(WECHAT_ALLOWED_ATTR).toContain("class");
    expect(WECHAT_ALLOWED_ATTR).not.toContain("onclick");
    const cleaned = sanitizeWechatHtml(
      '<table><tbody><tr><td><code class="language-python">x</code></td></tr></tbody></table>',
    );
    expect(cleaned).toContain("<table>");
    expect(cleaned).toContain("<td>");
    expect(cleaned).toContain('class="language-python"');
  });
});
