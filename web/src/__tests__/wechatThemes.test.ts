import { describe, expect, it } from "vitest";

import { BUILTIN_THEMES, resolveTokens } from "../wechatThemes";

describe("wechatThemes", () => {
  it("exposes six builtin themes", () => {
    expect(BUILTIN_THEMES.map((theme) => theme.key)).toEqual([
      "default", "minimal", "tech", "art", "academic", "poster",
    ]);
  });

  it("defaults match current rendering values", () => {
    const tokens = resolveTokens(undefined);
    expect(tokens.fontSize).toBe("15px");
    expect(tokens.lineHeight).toBe("1.85");
    expect(tokens.color).toBe("#374151");
    expect(tokens.headingColor).toBe("#111827");
    expect(tokens.blockquoteBg).toBe("#f8fafc");
    expect(tokens.codeBg).toBe("#f3f4f6");
    expect(tokens.imageRadius).toBe("8px");
    expect(tokens.sectionPadding).toBe("");
  });

  it("merges partial tokens over defaults", () => {
    expect(resolveTokens({ fontSize: "17px" }).fontSize).toBe("17px");
    expect(resolveTokens({ fontSize: "17px" }).color).toBe("#374151");
  });
});
