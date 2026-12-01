import { describe, expect, it } from "vitest";
import { markdownToWechat, sanitizeWechatHtml } from "../wechat";

describe("wechat html", () => {
  it("adds inline styles to headings, paragraphs and links", () => {
    const html = markdownToWechat("# 标题\n\n段落 **加粗** [链接](https://example.com)");
    expect(html).toContain("<h1 style=\"");
    expect(html).toContain("<p style=\"");
    expect(html).toContain("color:#2563eb");
    expect(html).toContain("<strong>加粗</strong>");
  });

  it("styles lists, quotes and code", () => {
    const html = markdownToWechat("- 一\n- 二\n\n> 引用\n\n`code`");
    expect(html).toContain("<ul style=\"");
    expect(html).toContain("<li style=\"");
    expect(html).toContain("<blockquote style=\"");
    expect(html).toContain("<code style=\"");
  });

  it("strips scripts, event handlers and javascript urls", () => {
    const raw =
      '<p onclick="alert(1)">正文</p><script>alert(1)</script><a href="javascript:alert(1)">x</a>';
    const clean = sanitizeWechatHtml(raw);
    expect(clean).not.toContain("script");
    expect(clean).not.toContain("onclick");
    expect(clean).not.toContain("javascript:");
    expect(clean).toContain("正文");
  });

  it("keeps images but limits width", () => {
    const html = markdownToWechat("![图](https://example.com/a.png)");
    expect(html).toContain("<img");
    expect(html).toContain("max-width:100%");
  });

  it("drops unquoted event handlers", () => {
    const clean = sanitizeWechatHtml("<img src=x onerror=alert(1)>");
    expect(clean).not.toContain("onerror");
  });

  it("drops single-quoted event handlers", () => {
    const clean = sanitizeWechatHtml("<img src='x' onerror='alert(1)'>");
    expect(clean).not.toContain("onerror");
  });

  it("drops entity-encoded javascript schemes in markdown links", () => {
    const html = markdownToWechat("[x](javascript&colon;alert(1))");
    expect(html).not.toContain("javascript");
  });

  it("drops numeric-entity javascript schemes in markdown links", () => {
    const html = markdownToWechat("[x](&#106;avascript:alert(1))");
    expect(html).not.toContain("javascript");
    // "&#106;avascript" does not literally contain "javascript", so also assert the href is gone.
    expect(html).not.toContain('href="&#106;');
  });

  it("removes script blocks with their content", () => {
    const clean = sanitizeWechatHtml("<script>alert(1)</script><p>正文</p>");
    expect(clean).not.toContain("alert");
    expect(clean).toContain("正文");
  });

  it("keeps safe http links", () => {
    const clean = sanitizeWechatHtml('<a href="https://example.com">ok</a>');
    expect(clean).toContain('href="https://example.com"');
  });
});

describe("markdownToWechat with theme", () => {
  it("applies theme tokens to paragraph styles", () => {
    const html = markdownToWechat("# 标题\n\n正文", {
      fontSize: "17px",
      lineHeight: "2",
      color: "#0f172a",
      headingColor: "#0f172a",
      blockquoteBg: "#eef2ff",
      codeBg: "#e2e8f0",
      imageRadius: "12px",
      sectionPadding: "",
    });
    expect(html).toContain("font-size:17px");
    expect(html).toContain("line-height:2");
    expect(html).toContain("color:#0f172a");
  });

  it("keeps default output identical when no theme is given", () => {
    expect(markdownToWechat("正文")).toBe(markdownToWechat("正文", undefined));
  });
});